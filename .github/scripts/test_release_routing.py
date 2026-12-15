import unittest
from unittest.mock import patch
import qa_internal_mover as m
from test_qa_internal_mover import issue, pr, user, ORG, REPO

WINDOW = ["2026-12-01T00:00:00Z", "2026-12-16T00:00:00Z", "v2.0.21"]
NEXT = [WINDOW[1], "2027-01-06T00:00:00Z", "v2.0.22"]
OPTIONS = [{"name": "v2.0.21", "id": "a"}, {"name": "v2.0.22", "id": "b"}]


def fields(ids):
    return {"pageInfo": {"hasNextPage": False}, "nodes": [
        {"field": {"id": m.RELEASE_FIELD}, "options": [{"id": i} for i in ids]}]}


class Routes(unittest.TestCase):
    def test_merge_time_not_run_time(self):
        for stamp, expected in [(WINDOW[0], "a"), (NEXT[0], "b")]:
            self.assertEqual(m.release_at(stamp, [WINDOW, NEXT], OPTIONS)["id"], expected)

    def test_fail_closed(self):
        for windows, options in [([], OPTIONS), ([WINDOW, WINDOW], OPTIONS),
                                 ([WINDOW], []), ([WINDOW], OPTIONS * 2),
                                 ([NEXT], OPTIONS), ([["bad", NEXT[1], NEXT[2]]], OPTIONS)]:
            with self.assertRaises(ValueError):
                m.release_at(WINDOW[0], windows, options)

    def test_partial_reference_is_reported_without_mutation(self):
        logs = []
        record = pr(repository={"owner": {"login": ORG}, "name": REPO},
                    body="Refs #42, #53", mergedAt=WINDOW[0])
        with patch.object(m, "gql") as api:
            m.process(record, {}, logs.append)
            api.assert_not_called()
        self.assertIn("manual", logs[0])
        self.assertIn("#42", logs[0])

    def setUp(self):
        self.record = issue(stateReason=None, assignees={"nodes": [user("old")]},
            projectItems={"nodes": [{"id": "item", "project": {"id": "p"},
                           "fieldValueByName": {"name": "In review"}}], "pageInfo": {"hasNextPage": False}},
            linkedPullRequests={"nodes": [], "pageInfo": {"hasNextPage": False}},
            issueFieldValues=fields(["b", "c"]))
        self.project = dict(id="p", field_id="f", option_id="o", windows=[WINDOW], options=OPTIONS)

    def run_move(self):
        m.handle_issue(pr(mergedAt=WINDOW[0]), "pr", self.record, "ticket", (ORG, REPO),
                       ("old", "reviewed", True), self.project, lambda _: None)

    @patch.object(m, "DRY_RUN", False)
    @patch.object(m, "rest")
    @patch.object(m, "gql")
    def test_replaces_all_and_verifies_before_qa(self, api, rest):
        api.side_effect = [{"setIssueFieldValue": {"issue": {"issueFieldValues": fields(["a"])}}}, {"updateProjectV2ItemFieldValue":{"projectV2Item":{"fieldValueByName":{"optionId":"o"}}}}]
        self.run_move()
        self.assertEqual(api.call_args_list[0].kwargs["options"], ["a"])
        self.assertIn("updateProjectV2ItemFieldValue", api.call_args_list[1].args[0])
        rest.assert_called_once()

    @patch.object(m, "DRY_RUN", False)
    @patch.object(m, "gql")
    @patch.object(m, "rest")
    def test_wrong_status_cannot_announce_success(self, rest, api):
        self.record["issueFieldValues"] = fields(["a"])
        api.return_value = {"updateProjectV2ItemFieldValue":{"projectV2Item":{"fieldValueByName":None}}}
        with self.assertRaisesRegex(RuntimeError, "Status verification"):
            self.run_move()
        rest.assert_not_called()

    @patch.object(m, "DRY_RUN", False)
    @patch.object(m, "gql")
    def test_failed_readback_never_advances(self, api):
        api.return_value = {"setIssueFieldValue": {"issue": {"issueFieldValues": fields(["a","b"])}}}
        with self.assertRaises(RuntimeError):
            self.run_move()
        api.assert_called_once()

    @patch.object(m, "DRY_RUN", False)
    @patch.object(m, "gql")
    def test_cancelled_and_already_tested_unchanged(self, api):
        for reason in ("DUPLICATE", "NOT_PLANNED"):
            self.record["stateReason"] = reason
            self.run_move()
        self.record["stateReason"] = None
        self.record["projectItems"]["nodes"][0]["fieldValueByName"]["name"] = "QA external"
        self.run_move()
        api.assert_not_called()

    @patch.object(m, "DRY_RUN", True)
    @patch.object(m, "gql")
    def test_preview(self, api):
        self.run_move()
        api.assert_not_called()

    @patch.object(m, "DRY_RUN", False)
    @patch.object(m, "gql")
    def test_incomplete_fields_are_not_overwritten(self, api):
        self.record["issueFieldValues"]["pageInfo"]["hasNextPage"] = True
        with self.assertRaises(RuntimeError):
            self.run_move()
        api.assert_not_called()

    @patch.object(m, "DRY_RUN", False)
    @patch.object(m, "gql")
    def test_missing_window_cannot_move_a_ticket(self, api):
        self.project["windows"] = []
        with self.assertRaises(ValueError):
            self.run_move()
        api.assert_not_called()

    @patch.object(m, "DRY_RUN", False)
    @patch.object(m, "gql")
    def test_retry_after_success_is_a_noop(self, api):
        self.record["projectItems"]["nodes"][0]["fieldValueByName"]["name"] = "QA internal"
        self.run_move()
        api.assert_not_called()

    def test_agent_cannot_supply_a_human_approval(self):
        with patch.object(m, "ACTIVE_PEOPLE", {"kiodreambau"}):
            self.assertFalse(m.is_human(user("kiodreambau")))

class DeliveryMarker(unittest.TestCase):
    def test_exact_complete_line(self):
        self.assertEqual(m.delivery_refs("QA-ready: ORISO-Admin#42", ORG, REPO),
                         [(ORG, "ORISO-Admin", 42)])
        for body in ["Refs #42", "> QA-ready: ORISO-Admin#42", "QA-ready: ORISO-Admin#42 pending",
                     "QA-ready: other/repo#42", "QA-ready: missing, Closes #1", "QA-ready: ORISO-Admin#42, #43"]:
            self.assertEqual(m.delivery_refs(body, ORG, REPO), [])

    @patch.object(m, "gql")
    def test_empty_field_upsert(self, api):
        api.return_value = {"setIssueFieldValue":{"issue":{"issueFieldValues":fields(["a"])}}}
        m.replace_release({"id":"item","issueFieldValues":fields([])}, "a")
        self.assertIn("setIssueFieldValue", api.call_args.args[0])

    def test_examples_are_not_handoffs(self):
        for body in ["~~~\nQA-ready: ORISO-Admin#42\n~~~", "<!--\nCloses #1\n-->",
                     "Do not use Closes #1", "> Closes #1", "    Closes #1"]:
            self.assertEqual(m.delivery_refs(body, ORG, REPO), [])

    def test_issue_prefix_is_manual_only(self):
        logs = []
        record = pr(repository={"owner":{"login":ORG}, "name":REPO},
                    body="Issue: ORISO-Admin#1702.", mergedAt=WINDOW[0])
        with patch.object(m, "gql") as api:
            m.process(record, {}, logs.append)
            api.assert_not_called()
        self.assertIn("ORISO-Admin#1702: partial link", logs[0])

    def test_examples_cannot_add_or_hide_a_reference(self):
        body = "~~~\n<!--\n~~~\nCloses #1. Example: `Closes #2`\n<!--\nCloses #3\n-->"
        self.assertEqual(m.delivery_refs(body, ORG, REPO), [(ORG, REPO, 1)])

    def test_literal_comment_inside_inline_code(self):
        for literal in ["`<!--`", "``<!--``"]:
            self.assertEqual(m.delivery_refs("Example " + literal + "\nCloses #1", ORG, REPO),
                             [(ORG, REPO, 1)])

class SetupChecks(unittest.TestCase):
    def test_validate_all_windows_before_writes(self):
        for windows in ([], [WINDOW, WINDOW], [WINDOW, [NEXT[0],NEXT[1],"unknown"]],
                        [[WINDOW[1],WINDOW[0],WINDOW[2]]]):
            with self.assertRaises(ValueError):
                m.validate_windows(windows, OPTIONS)
        m.validate_windows([NEXT,WINDOW], OPTIONS)

    def test_preview_reports_access_without_requiring_write_access(self):
        with self.assertRaises(RuntimeError):
            m.check_access({"viewerCanUpdate":False}, False)
        m.check_access({"viewerCanUpdate":False}, True)
        m.check_access({"viewerCanUpdate":True}, False)
