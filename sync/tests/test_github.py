"""Offline tests for the GitHub plan:  cd sync && python -m unittest discover -s tests"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from connectors import github  # noqa: E402
from registry import Member, Membership, Registry, Unit  # noqa: E402


def registry():
    reg = Registry()
    reg.units = {1: Unit(1, "Competition", "Project", 0, "competition"),
                 2: Unit(2, "Propulsion", "Team", 1, "propulsion"),
                 3: Unit(3, "Finance", "Pole", 0, "")}
    reg.members = {1: Member(1, "Giulia", "g@x", "Active", "Giulia-GH"),
                   2: Member(2, "Noah", "n@x", "Active", "noah-gh"),
                   3: Member(3, "Quentin", "q@x", "Alumni", "quentin-gh"),
                   4: Member(4, "Ian", "i@x", "Active", ""),
                   5: Member(5, "Hugo", "h@x", "Active", "hugo-gh")}
    reg.memberships = [Membership(1, 1, 2, "Lead", True), Membership(2, 2, 2, "Member", True),
                       Membership(3, 3, 2, "Lead", True),    # alumni -> ignored
                       Membership(4, 4, 2, "Member", True),  # no GitHub username -> warning
                       Membership(5, 5, 3, "Lead", True),    # unit without a team -> ignored
                       Membership(6, 2, 1, "Member", False)]  # inactive -> ignored
    return reg


class GitHubPlan(unittest.TestCase):
    def test_desired_state(self):
        desired, warnings = github.desired_state(registry())
        self.assertEqual(desired, {"propulsion": {"giulia-gh": "maintainer", "noah-gh": "member"}})
        self.assertEqual(len(warnings), 1)
        self.assertIn("Ian", warnings[0])

    def test_plan_adds_promotes_and_removes_only_managed_users(self):
        reg = registry()
        desired, _ = github.desired_state(reg)
        current = {"propulsion": {"noah-gh": "maintainer", "quentin-gh": "member", "external-bot": "member"}}
        actions = github.plan(desired, current, github.managed_users(reg))
        ops = {(a["op"], a["user"]) for a in actions}
        self.assertEqual(ops, {("add", "giulia-gh"), ("set_role", "noah-gh"), ("remove", "quentin-gh")})
        # external-bot is not in the registry, so it is never removed

    def test_missing_team_is_skipped(self):
        desired = {"avionics": {"a": "member"}}
        self.assertEqual(github.plan(desired, {}, {"a"}), [])


if __name__ == "__main__":
    unittest.main()
