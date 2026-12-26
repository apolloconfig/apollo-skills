from __future__ import annotations

import subprocess
import sys
import unittest
from unittest import mock
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import contributor_promotion_review as cpr


class ContributorPromotionReviewTest(unittest.TestCase):
    def test_is_automation_account_recognizes_service_accounts(self):
        self.assertTrue(cpr.is_automation_account("copilot-pull-request-reviewer"))
        self.assertTrue(cpr.is_automation_account("copilot-swe-agent"))
        self.assertTrue(cpr.is_automation_account("dosubot"))
        self.assertTrue(cpr.is_automation_account("hound"))
        self.assertTrue(cpr.is_automation_account("codecov"))
        self.assertTrue(cpr.is_automation_account("apolloconfig-pr-steward"))
        self.assertTrue(cpr.is_automation_account("chatgpt-codex-connector"))

    def test_actor_types_filter_unknown_bots_but_keep_human_replies(self):
        repo = "apolloconfig/apollo"
        timestamp = "2026-03-10T00:00:00Z"
        bot = {"__typename": "Bot", "login": "new-review-service"}
        user = {"__typename": "User", "login": "Alice"}
        comments = {
            "nodes": [
                {"author": bot, "createdAt": timestamp, "url": "bot-comment"},
                {"author": user, "createdAt": timestamp, "url": "human-comment"},
            ]
        }
        thread = {"repository": {"nameWithOwner": repo}, "author": bot, "comments": comments}
        pr = {
            **thread,
            "mergedAt": timestamp,
            "url": "pr",
            "reviews": {
                "nodes": [
                    {"author": {**bot, "login": "another-service"}, "submittedAt": timestamp, "url": "bot-review"},
                    {"author": user, "submittedAt": timestamp, "url": "review"},
                ]
            },
        }

        contributors = cpr.aggregate_recent_activity(
            pr_nodes=[pr],
            issue_nodes=[{**thread, "author": {"login": "bob"}}],
            discussion_nodes_by_repo={repo: [{**thread, "author": {"login": "bob"}}]},
            allowed_repos={repo},
            policy=cpr.load_policy(cpr.DEFAULT_POLICY_FILE),
            ignored_logins=set(),
            aliases={},
            cutoff=cpr.iso_to_datetime(timestamp),
        )

        self.assertEqual({"alice"}, set(contributors))
        breakdown = contributors["alice"]["recentBreakdown"]
        for field in ("reviews", "prComments", "issueComments", "discussionComments"):
            self.assertEqual(1, breakdown[field], field)

    def test_issue_comment_pagination_is_independent_of_search_pages(self):
        repo = "apolloconfig/apollo"
        timestamp = "2026-03-10T00:00:00Z"

        def connection(nodes, cursor=None):
            return {"nodes": nodes, "pageInfo": {"hasNextPage": bool(cursor), "endCursor": cursor}}

        def comment(login, url, created=timestamp):
            return {"author": {"login": login}, "url": url, "createdAt": created}

        issue = {
            "id": "long",
            "repository": {"nameWithOwner": repo},
            "author": {"login": "alice"},
            "comments": connection([comment("old", "old", "2025-01-01T00:00:00Z")], "page2"),
        }
        excluded = {**issue, "id": "excluded", "repository": {"nameWithOwner": "apolloconfig/.github"}}
        short = {**issue, "id": "short", "comments": connection([comment("carol", "short")])}
        second = comment("bob", "second")
        pages = {
            "page2": connection([second, comment("old-alice", "self")], "page3"),
            "page3": connection([
                second,
                comment("bob", "third"),
                comment("ignored", "ignored"),
                {"author": {"__typename": "Bot", "login": "service"}, "url": "bot", "createdAt": timestamp},
                {"author": None, "url": "deleted", "createdAt": timestamp},
            ]),
        }

        def graphql(query, variables):
            if "searchQuery" in variables:
                search = {None: connection([issue, excluded], "next"), "next": connection([short])}
                return {"data": {"search": search[variables["cursor"]]}}
            self.assertEqual("long", variables["id"])
            return {"data": {"node": {"comments": pages[variables["cursor"]]}}}

        with mock.patch.object(cpr, "gh_graphql_json", side_effect=graphql) as request:
            issues = cpr.fetch_recent_issues("apolloconfig", "2026-03-10", allowed_repos={repo})

        self.assertEqual(4, request.call_count)
        contributors = cpr.aggregate_recent_activity(
            pr_nodes=[],
            issue_nodes=issues,
            discussion_nodes_by_repo={},
            allowed_repos={repo},
            policy=cpr.load_policy(cpr.DEFAULT_POLICY_FILE),
            ignored_logins={"ignored"},
            aliases={"old-alice": "alice"},
            cutoff=cpr.iso_to_datetime(timestamp),
        )
        self.assertEqual({"bob", "carol"}, set(contributors))
        self.assertEqual(2, contributors["bob"]["recentBreakdown"]["issueComments"])
        self.assertEqual({"second", "third"}, {e["url"] for e in contributors["bob"]["recentEvidence"]})

    def test_incomplete_comment_pagination_does_not_silently_undercount(self):
        for node in (
            None,
            {"comments": {"nodes": [], "pageInfo": {"hasNextPage": True, "endCursor": None}}},
            {"comments": {"nodes": [], "pageInfo": {"hasNextPage": True, "endCursor": "same"}}},
        ):
            with self.subTest(node=node):
                comments = {"nodes": [], "pageInfo": {"hasNextPage": True, "endCursor": "same"}}
                issue = {"id": "long", "comments": comments}
                with mock.patch.object(cpr, "gh_graphql_json", side_effect=[{"data": {"node": node}}]) as request:
                    with self.assertRaises(RuntimeError):
                        cpr.fetch_remaining_issue_comments(issue)
                request.assert_called_once()

    def test_history_excludes_self_reviews_from_evidence_and_pmc_threshold(self):
        contributor = cpr.new_contributor("alice")
        contributor.update(currentRole="committer", recentScore=30, recentRepos=["org/a", "org/b"])
        policy = cpr.load_policy(cpr.DEFAULT_POLICY_FILE)

        def search(query, *, limit):
            if "reviewed-by:alice" in query:
                other = {"html_url": "other-pr", "created_at": "2026-01-01T00:00:00Z"}
                own = {"html_url": "own-pr", "created_at": "2025-01-01T00:00:00Z"}
                if "-author:alice" in query:
                    return {"totalCount": 14, "items": [other]}
                return {"totalCount": 15, "items": [other, own]}
            return {"totalCount": 10, "items": []}

        with mock.patch.object(cpr, "search_issues", side_effect=search):
            cpr.enrich_history(contributor, policy=policy, include_discussions=False)

        history = contributor["history"]
        self.assertEqual(14, history["reviewedPullRequests"])
        self.assertEqual(["other-pr"], [item["url"] for item in history["keyEvidence"]])
        self.assertEqual(["2026-Q1"], history["activityQuarters"])
        recommendation, blockers = cpr.build_recommendation(contributor, policy["thresholds"])
        self.assertEqual(cpr.SECTION_CONTINUE, recommendation["key"])
        self.assertIn("Historical reviewed PR thread count is below 15.", blockers)

    def test_normalize_login_breaks_alias_cycle(self):
        aliases = {"alice": "bob", "bob": "alice"}

        normalized = cpr.normalize_login("alice", aliases)

        self.assertEqual("alice", normalized)

    def test_parse_team_roles_distinguishes_pmcs_and_committers(self):
        markdown = """
### Project Management Committee(PMC)

| GitHub ID | Name |
| --------- | ---- |
| FooBar    | Foo  |

### Committer

| GitHub ID | Name |
| --------- | ---- |
| BarBaz    | Bar  |
| FooBar    | Foo  |
"""

        roles = cpr.parse_team_roles(markdown)

        self.assertEqual({"foobar"}, roles[cpr.SECTION_PMCS])
        self.assertEqual({"barbaz", "foobar"}, roles[cpr.SECTION_COMMITTERS])

    def test_membership_requests_require_sponsors_or_acceptance_reply(self):
        aliases = {}
        issues = [
            {
                "number": 10,
                "title": "REQUEST: New membership for <alice>",
                "body": "### GitHub Username\n\n@alice\n",
            },
            {
                "number": 11,
                "title": "REQUEST: New membership for bob",
                "body": "### GitHub Username\n\n@bob\n",
            },
        ]
        comments_by_issue = {
            10: [
                {"user": {"login": "pmc1"}, "body": "+1"},
                {"user": {"login": "pmc2"}, "body": "+1"},
            ],
            11: [
                {
                    "user": {"login": "pmc1"},
                    "body": "@bob You have been added to the Apollo organization, please check the invitation from GitHub.",
                }
            ],
        }

        members = cpr.resolve_members_from_membership_requests(
            issues,
            comments_by_issue,
            {"pmc1", "pmc2"},
            {"pmc1", "pmc2", "committer1"},
            aliases,
        )

        self.assertEqual({"alice", "bob"}, members)

    def test_recent_aggregation_filters_bots_and_self_interactions(self):
        policy = {
            "scoreWeights": {
                "merged_pr": 8,
                "open_pr": 4,
                "review": 3,
                "pr_comment": 1,
                "issue_comment": 1,
                "extra_repo_bonus": 2,
            }
        }
        pr_nodes = [
            {
                "title": "Improve namespace validation",
                "url": "https://example/pr/1",
                "mergedAt": "2026-03-10T00:00:00Z",
                "updatedAt": "2026-03-11T00:00:00Z",
                "createdAt": "2026-03-09T00:00:00Z",
                "repository": {"nameWithOwner": "apolloconfig/apollo"},
                "author": {"login": "alice"},
                "reviews": {
                    "nodes": [
                        {
                            "url": "https://example/pr/1/reviews/1",
                            "submittedAt": "2026-03-10T01:00:00Z",
                            "author": {"login": "bob"},
                        },
                        {
                            "url": "https://example/pr/1/reviews/2",
                            "submittedAt": "2026-03-10T02:00:00Z",
                            "author": {"login": "alice"},
                        },
                    ]
                },
                "comments": {
                    "nodes": [
                        {
                            "url": "https://example/pr/1/comments/1",
                            "createdAt": "2026-03-10T03:00:00Z",
                            "author": {"login": "carol"},
                        },
                        {
                            "url": "https://example/pr/1/comments/2",
                            "createdAt": "2026-03-10T04:00:00Z",
                            "author": {"login": "coderabbitai"},
                        },
                    ]
                },
            },
            {
                "title": "Improve docs",
                "url": "https://example/pr/2",
                "mergedAt": "2026-03-12T00:00:00Z",
                "updatedAt": "2026-03-12T00:00:00Z",
                "createdAt": "2026-03-11T00:00:00Z",
                "repository": {"nameWithOwner": "apolloconfig/apollo-java"},
                "author": {"login": "alice"},
                "reviews": {"nodes": []},
                "comments": {"nodes": []},
            },
        ]
        issue_nodes = [
            {
                "title": "Need help",
                "url": "https://example/issues/1",
                "repository": {"nameWithOwner": "apolloconfig/apollo"},
                "author": {"login": "dave"},
                "comments": {
                    "nodes": [
                        {
                            "url": "https://example/issues/1/comments/1",
                            "createdAt": "2026-03-13T00:00:00Z",
                            "author": {"login": "bob"},
                        },
                        {
                            "url": "https://example/issues/1/comments/2",
                            "createdAt": "2026-03-13T01:00:00Z",
                            "author": {"login": "dave"},
                        },
                    ]
                },
            }
        ]

        contributors = cpr.aggregate_recent_activity(
            pr_nodes=pr_nodes,
            issue_nodes=issue_nodes,
            discussion_nodes_by_repo={},
            allowed_repos={"apolloconfig/apollo", "apolloconfig/apollo-java"},
            policy=policy,
            ignored_logins=set(),
            aliases={},
            cutoff=cpr.iso_to_datetime("2026-03-01T00:00:00Z"),
        )
        ranked = cpr.finalize_recent_contributors(contributors, {"scoreWeights": policy["scoreWeights"], "maxRepoBonus": 6})
        alice = next(item for item in ranked if item["login"] == "alice")
        bob = next(item for item in ranked if item["login"] == "bob")
        carol = next(item for item in ranked if item["login"] == "carol")

        self.assertEqual(18, alice["recentScore"])
        self.assertEqual(2, alice["recentBreakdown"]["mergedPrs"])
        self.assertEqual(2, alice["recentBreakdown"]["repoBonus"])
        self.assertEqual(4, bob["recentScore"])
        self.assertEqual(1, bob["recentBreakdown"]["reviews"])
        self.assertEqual(1, bob["recentBreakdown"]["issueComments"])
        self.assertEqual(1, carol["recentScore"])
        self.assertEqual(1, carol["recentBreakdown"]["prComments"])

    def test_recent_aggregation_ignores_events_outside_cutoff(self):
        policy = {
            "scoreWeights": {
                "merged_pr": 8,
                "open_pr": 4,
                "review": 3,
                "pr_comment": 1,
                "issue_comment": 1,
                "extra_repo_bonus": 2,
            }
        }
        cutoff = cpr.iso_to_datetime("2026-03-01T00:00:00Z")
        pr_nodes = [
            {
                "title": "Old merged PR with a new comment",
                "url": "https://example/pr/10",
                "isDraft": False,
                "state": "MERGED",
                "mergedAt": "2026-01-10T00:00:00Z",
                "updatedAt": "2026-03-15T00:00:00Z",
                "createdAt": "2026-01-01T00:00:00Z",
                "repository": {"nameWithOwner": "apolloconfig/apollo"},
                "author": {"login": "alice"},
                "reviews": {
                    "nodes": [
                        {
                            "url": "https://example/pr/10/reviews/1",
                            "submittedAt": "2026-01-11T00:00:00Z",
                            "author": {"login": "bob"},
                        }
                    ]
                },
                "comments": {
                    "nodes": [
                        {
                            "url": "https://example/pr/10/comments/1",
                            "createdAt": "2026-03-15T01:00:00Z",
                            "author": {"login": "carol"},
                        }
                    ]
                },
            },
            {
                "title": "Recently updated open PR",
                "url": "https://example/pr/11",
                "isDraft": False,
                "state": "OPEN",
                "mergedAt": None,
                "updatedAt": "2026-03-16T00:00:00Z",
                "createdAt": "2026-02-20T00:00:00Z",
                "repository": {"nameWithOwner": "apolloconfig/apollo-java"},
                "author": {"login": "dave"},
                "reviews": {"nodes": []},
                "comments": {"nodes": []},
            },
        ]
        issue_nodes = [
            {
                "title": "Old issue with old and new comments",
                "url": "https://example/issues/20",
                "repository": {"nameWithOwner": "apolloconfig/apollo"},
                "author": {"login": "erin"},
                "comments": {
                    "nodes": [
                        {
                            "url": "https://example/issues/20/comments/1",
                            "createdAt": "2026-02-01T00:00:00Z",
                            "author": {"login": "frank"},
                        },
                        {
                            "url": "https://example/issues/20/comments/2",
                            "createdAt": "2026-03-17T00:00:00Z",
                            "author": {"login": "grace"},
                        },
                    ]
                },
            }
        ]

        contributors = cpr.aggregate_recent_activity(
            pr_nodes=pr_nodes,
            issue_nodes=issue_nodes,
            discussion_nodes_by_repo={},
            allowed_repos={"apolloconfig/apollo", "apolloconfig/apollo-java"},
            policy=policy,
            ignored_logins=set(),
            aliases={},
            cutoff=cutoff,
        )
        ranked = cpr.finalize_recent_contributors(contributors, {"scoreWeights": policy["scoreWeights"], "maxRepoBonus": 6})

        ranked_by_login = {item["login"]: item for item in ranked}
        self.assertNotIn("alice", ranked_by_login)
        self.assertNotIn("bob", ranked_by_login)
        self.assertEqual(1, ranked_by_login["carol"]["recentBreakdown"]["prComments"])
        self.assertEqual(4, ranked_by_login["dave"]["recentScore"])
        self.assertEqual(1, ranked_by_login["grace"]["recentBreakdown"]["issueComments"])
        self.assertNotIn("frank", ranked_by_login)

    def test_build_recommendation_prefers_committer_discussion_for_qualified_member(self):
        contributor = {
            "login": "alice",
            "currentRole": "member",
            "recentScore": 28,
            "recentRepos": ["apolloconfig/apollo", "apolloconfig/apollo-java"],
            "recentBreakdown": {
                "mergedPrs": 2,
                "openPrs": 0,
                "reviews": 5,
                "prComments": 1,
                "issueComments": 1,
                "discussionComments": 0,
                "repoBonus": 2,
                "qualifyingActivities": 7,
                "contributionTypes": 4,
            },
            "recentEvidence": [{"url": "https://example/pr/1", "kind": "merged_pr", "label": "Merged PR", "repo": "apolloconfig/apollo", "occurredAt": "2026-03-12T00:00:00Z", "score": 8}],
            "history": {
                "mergedPullRequests": 7,
                "authoredPullRequests": 8,
                "reviewedPullRequests": 9,
                "helpedIssues": 5,
                "discussionComments": 0,
                "communityHelpInteractions": 5,
                "activityQuarters": ["2025-Q4", "2026-Q1"],
                "activityQuarterCount": 2,
                "keyEvidence": [],
            },
        }

        recommendation, blockers = cpr.build_recommendation(
            contributor,
            {"member": 10, "committer_discussion": 24, "pmc_discussion": 30},
        )

        self.assertEqual(cpr.SECTION_COMMITTERS, recommendation["key"])
        self.assertEqual("Committer discussion", recommendation["label"])
        self.assertEqual([], blockers)

    def test_build_recommendation_downgrades_non_member_to_observe_first(self):
        contributor = {
            "login": "alice",
            "currentRole": "contributor",
            "recentScore": 30,
            "recentRepos": ["apolloconfig/apollo", "apolloconfig/apollo-java"],
            "recentBreakdown": {
                "mergedPrs": 2,
                "openPrs": 0,
                "reviews": 4,
                "prComments": 1,
                "issueComments": 1,
                "discussionComments": 0,
                "repoBonus": 2,
                "qualifyingActivities": 6,
                "contributionTypes": 4,
            },
            "recentEvidence": [{"url": "https://example/pr/1", "kind": "merged_pr", "label": "Merged PR", "repo": "apolloconfig/apollo", "occurredAt": "2026-03-12T00:00:00Z", "score": 8}],
            "history": {
                "mergedPullRequests": 8,
                "authoredPullRequests": 8,
                "reviewedPullRequests": 9,
                "helpedIssues": 5,
                "discussionComments": 0,
                "communityHelpInteractions": 5,
                "activityQuarters": ["2025-Q4", "2026-Q1"],
                "activityQuarterCount": 2,
                "keyEvidence": [],
            },
        }

        recommendation, blockers = cpr.build_recommendation(
            contributor,
            {"member": 10, "committer_discussion": 24, "pmc_discussion": 30},
        )

        self.assertEqual(cpr.SECTION_CONTINUE, recommendation["key"])
        self.assertEqual("Observe for member first", recommendation["label"])
        self.assertIn("Not currently recognized as member; observe for member first.", blockers)

    def test_search_issues_returns_empty_for_unsearchable_user(self):
        error = subprocess.CalledProcessError(
            1,
            ["gh", "api"],
            stderr=(
                "gh: Validation Failed (HTTP 422)\n"
                '{"message":"Validation Failed","errors":[{"message":"The listed users cannot be searched either because '
                'the users do not exist or you do not have permission to view the users.","resource":"Search","field":"q","code":"invalid"}]}'
            ),
        )

        with mock.patch.object(cpr, "gh_api_json", side_effect=error):
            result = cpr.search_issues("org:apolloconfig is:pr author:ghost is:merged", limit=20)

        self.assertEqual({"totalCount": 0, "items": [], "searchUnavailable": True}, result)

    def test_search_issues_waits_and_retries_after_rate_limit(self):
        error = subprocess.CalledProcessError(
            1,
            ["gh", "api"],
            stderr=(
                "gh: API rate limit exceeded for user ID 1 (HTTP 403)\n"
                '{"message":"API rate limit exceeded for user ID 1","status":"403"}'
            ),
        )

        with mock.patch.object(
            cpr,
            "gh_api_json",
            side_effect=[error, {"total_count": 1, "items": [{"html_url": "https://example/pr/1"}]}],
        ), mock.patch.object(cpr, "wait_for_search_rate_limit_reset") as wait_mock:
            result = cpr.search_issues("org:apolloconfig is:pr author:alice is:merged", limit=20)

        wait_mock.assert_called_once_with()
        self.assertEqual(1, result["totalCount"])
        self.assertEqual(1, len(result["items"]))

    def test_build_recommendation_keeps_incomplete_history_conservative(self):
        contributor = {
            "login": "ghost",
            "currentRole": "contributor",
            "recentScore": 25,
            "recentRepos": ["apolloconfig/apollo"],
            "recentBreakdown": {
                "mergedPrs": 0,
                "openPrs": 0,
                "reviews": 0,
                "prComments": 4,
                "issueComments": 21,
                "discussionComments": 0,
                "repoBonus": 0,
                "qualifyingActivities": 25,
                "contributionTypes": 2,
            },
            "recentEvidence": [{"url": "https://example/issues/1", "kind": "issue_comment", "label": "Issue comment", "repo": "apolloconfig/apollo", "occurredAt": "2026-03-12T00:00:00Z", "score": 1}],
            "history": {
                "authoredPullRequests": 0,
                "mergedPullRequests": 0,
                "reviewedPullRequests": 0,
                "helpedIssues": 0,
                "discussionComments": 0,
                "communityHelpInteractions": 0,
                "activityQuarters": ["2026-Q1"],
                "activityQuarterCount": 1,
                "keyEvidence": [],
                "searchUnavailable": True,
            },
        }

        recommendation, blockers = cpr.build_recommendation(
            contributor,
            {"member": 10, "committer_discussion": 24, "pmc_discussion": 30},
        )

        self.assertEqual(cpr.SECTION_CONTINUE, recommendation["key"])
        self.assertEqual("Continue observing", recommendation["label"])
        self.assertIn("Historical GitHub search evidence is incomplete for this login.", blockers)

    def test_build_recommendation_requires_merged_pr_for_member(self):
        contributor = {
            "login": "open-pr-only",
            "currentRole": "contributor",
            "recentScore": 11,
            "recentRepos": ["apolloconfig/apollo", "apolloconfig/apollo-openapi"],
            "recentBreakdown": {
                "mergedPrs": 0,
                "openPrs": 2,
                "reviews": 0,
                "prComments": 0,
                "issueComments": 1,
                "discussionComments": 0,
                "repoBonus": 2,
                "qualifyingActivities": 3,
                "contributionTypes": 2,
            },
            "recentEvidence": [{"url": "https://example/pr/1", "kind": "open_pr", "label": "Open PR", "repo": "apolloconfig/apollo", "occurredAt": "2026-03-12T00:00:00Z", "score": 4}],
            "history": {
                "authoredPullRequests": 2,
                "mergedPullRequests": 0,
                "reviewedPullRequests": 0,
                "helpedIssues": 1,
                "discussionComments": 0,
                "communityHelpInteractions": 1,
                "activityQuarters": ["2026-Q1"],
                "activityQuarterCount": 1,
                "keyEvidence": [],
                "searchUnavailable": False,
            },
        }

        recommendation, blockers = cpr.build_recommendation(
            contributor,
            {"member": 10, "committer_discussion": 24, "pmc_discussion": 30},
        )

        self.assertEqual(cpr.SECTION_CONTINUE, recommendation["key"])
        self.assertEqual("Continue observing", recommendation["label"])
        self.assertIn("No merged PR evidence yet; wait for landed contributions before recommending member.", blockers)

    def test_render_summary_contains_all_sections(self):
        payload = {
            "generatedAt": "2026-03-28T00:00:00Z",
            "windowStart": "2025-12-18",
            "windowEnd": "2026-03-28",
            "org": "apolloconfig",
            "topN": 3,
            "reposScanned": ["apolloconfig/apollo"],
            "rankedContributors": [
                {
                    "login": "alice",
                    "currentRole": "member",
                    "recentScore": 28,
                    "recentRepos": ["apolloconfig/apollo"],
                    "recentBreakdown": {
                        "mergedPrs": 1,
                        "openPrs": 0,
                        "reviews": 4,
                        "prComments": 1,
                        "issueComments": 1,
                        "discussionComments": 0,
                        "repoBonus": 0,
                        "qualifyingActivities": 6,
                        "contributionTypes": 4,
                    },
                    "recentEvidence": [
                        {
                            "kind": "merged_pr",
                            "label": "Merged PR: example",
                            "repo": "apolloconfig/apollo",
                            "url": "https://example/pr/1",
                            "occurredAt": "2026-03-12T00:00:00Z",
                            "score": 8,
                        }
                    ],
                    "history": {
                        "mergedPullRequests": 7,
                        "authoredPullRequests": 8,
                        "reviewedPullRequests": 9,
                        "helpedIssues": 5,
                        "discussionComments": 0,
                        "communityHelpInteractions": 5,
                        "activityQuarters": ["2025-Q4", "2026-Q1"],
                        "activityQuarterCount": 2,
                        "keyEvidence": [],
                    },
                    "recommendation": {
                        "key": cpr.SECTION_COMMITTERS,
                        "label": "Committer discussion",
                        "rationale": ["Strong sustained member activity."],
                        "manualChecks": ["PMC nomination remains manual."],
                        "blockers": [],
                    },
                    "blockers": [],
                }
            ],
            "recommendations": {
                cpr.SECTION_MEMBERS: [],
                cpr.SECTION_COMMITTERS: [
                    {
                        "login": "alice",
                        "currentRole": "member",
                        "recentScore": 28,
                        "label": "Committer discussion",
                        "blockers": [],
                    }
                ],
                cpr.SECTION_PMCS: [],
                cpr.SECTION_CONTINUE: [],
            },
            "notes": ["Recent score includes merged/open PRs, reviews, PR comments, issue comments, and repository bonus."],
        }

        summary = cpr.render_summary(payload)

        self.assertIn("## Top 3 Recent Contributors", summary)
        self.assertIn("## Recommend Member", summary)
        self.assertIn("## Recommend Committer Discussion", summary)
        self.assertIn("## Recommend PMC Discussion", summary)
        self.assertIn("## Continue Observing / Manual Checks", summary)
        self.assertIn("https://example/pr/1", summary)


if __name__ == "__main__":
    unittest.main()
