"""Offline tests for the Slack import:  cd sync && python -m unittest discover -s tests"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import import_slack as imp  # noqa: E402


def user(uid, email, first="", last="", real="", **flags):
    return {"id": uid, "profile": {"email": email, "first_name": first, "last_name": last, "real_name": real}, **flags}


USERS = [
    user("U1", "Alice@ERT.ch", "Alice", "Martin"),
    user("U2", "bob@gmail.com", real="Bob van der Berg"),
    user("U3", "", "No", "Email"),
    user("B1", "bot@x", "Bot", is_bot=True),
    {"id": "USLACKBOT", "profile": {}},
    user("U4", "old@ert.ch", "Old", "Timer", deleted=True),
    user("U5", "alice@ert.ch", "Alice", "Again"),               # same email as U1
    user("U6", "guest@partner.com", "Gus", "Guest", is_restricted=True),
]


class Classify(unittest.TestCase):
    def test_skips_and_normalises(self):
        people, skipped = imp.classify(USERS, include_deactivated=False)
        self.assertEqual([p["email"] for p in people], ["alice@ert.ch", "bob@gmail.com", "guest@partner.com"])
        self.assertEqual(skipped, {"bots": 2, "no email": 1, "deactivated": 1, "duplicate email": 1})
        bob = people[1]
        self.assertEqual((bob["first"], bob["last"]), ("Bob", "van der Berg"))
        self.assertEqual(people[2]["note"], "Slack guest")
        self.assertTrue(all(p["status"] == "Unknown" for p in people))

    def test_deactivated_become_inactive_on_request(self):
        people, _ = imp.classify(USERS, include_deactivated=True)
        old = [p for p in people if p["email"] == "old@ert.ch"][0]
        self.assertEqual(old["status"], "Inactive")


class Plan(unittest.TestCase):
    def test_upsert_by_email_never_overwrites(self):
        people, _ = imp.classify(USERS, include_deactivated=False)
        existing = [
            {"id": 7, "fields": {"Email": "ALICE@ert.ch", "First_name": "Alicia", "Last_name": "", "Slack_id": "",
                                 "Status": "Active"}},
        ]
        adds, updates = imp.plan(people, existing)
        self.assertEqual(sorted(a["Email"] for a in adds), ["bob@gmail.com", "guest@partner.com"])
        self.assertEqual(updates, [{"id": 7, "fields": {"Slack_id": "U1", "Last_name": "Martin"}}])  # name kept

    def test_second_run_adds_nothing(self):
        people, _ = imp.classify(USERS, include_deactivated=False)
        adds, _ = imp.plan(people, [])
        existing = [{"id": i, "fields": f} for i, f in enumerate(adds, 1)]
        self.assertEqual(imp.plan(people, existing), ([], []))


if __name__ == "__main__":
    unittest.main()
