import unittest

import _util  # noqa: F401
from brain_validate import PRIVACY_PATTERNS, scan_privacy

# Every sensitive-looking value is assembled at runtime so the repo has no literals.
IPV4 = ".".join(["10", "0", "0", "5"])
IPV6_FULL = ":".join(["2001", "db8", "0", "0", "0", "0", "0", "1"])
IPV6_SHORT = "fe80" + "::" + "1"
MAC = ":".join(["02", "00", "5e", "10", "20", "30"])
MAC_DASH = "-".join(["02", "00", "5E", "10", "20", "30"])
TAILNET_HOST = "build-box." + "ts" + "." + "net"
LAN_HOST = "printer." + "lan"
KEY_BLOCK = "-" * 5 + "BEGIN " + "RSA " + "PRIVATE" + " KEY" + "-" * 5
GH = "gh" + "p_" + "A1b2" * 9
SK = "s" + "k-" + "a1B2" * 6
AWS = "AK" + "IA" + "ABCDEFGHIJKLMNOP"
SLACK = "xo" + "xb-" + "1234567890-abc"
BEARER = "Authorization: " + "Bearer " + "x" * 30
ASSIGN = "pass" + "word = " + "hunter2hunter"


def names(text):
    return {name for _, name in scan_privacy(text)}


class PrivacyTests(unittest.TestCase):
    def test_table_shape(self):
        self.assertEqual(len({p.name for p in PRIVACY_PATTERNS}), len(PRIVACY_PATTERNS))

    def test_detects(self):
        cases = [
            (f"server at {IPV4} today", "ipv4-address"),
            (f"addr {IPV6_FULL}", "ipv6-address"),
            (f"link-local {IPV6_SHORT}.", "ipv6-address"),
            (f"nic {MAC}", "mac-address"),
            (f"nic {MAC_DASH}", "mac-address"),
            (f"ssh to {TAILNET_HOST}", "private-hostname"),
            (f"print on {LAN_HOST}", "private-hostname"),
            ("see nas.home." + "arpa", "private-hostname"),
            (KEY_BLOCK, "private-key"),
            (f"token {GH}", "github-token"),
            (f"key {SK}", "api-key"),
            (f"id {AWS}", "aws-access-key"),
            (f"slack {SLACK}", "slack-token"),
            (BEARER, "bearer-token"),
            (ASSIGN, "secret-assignment"),
            ("api_key: " + "'abcdef123456'", "secret-assignment"),
        ]
        for text, expected in cases:
            with self.subTest(expected=expected):
                self.assertIn(expected, names(text))

    def test_clean_text(self):
        clean = [
            "Version 1.2.3 shipped on 2026-01-05 at 12:30:45.",
            "event 0f8c1e2a-3b4d-4c5e-8f60-7a8b9c0d1e2f for www.example.test",
            "Use std::vector and Foo::add in the example.",
            "The password is in the team password manager.",
            "password: <redacted>",
            "token: none",
            "Ask Sam about the staging server.",
            ".".join(["300", "1", "1", "1"]) + " is not an address",
            "Current State.md and projects/example-acme-website.md",
            "task" + "-" + "management-board-for-the-whole-team",
        ]
        for text in clean:
            with self.subTest(text=text):
                self.assertEqual(scan_privacy(text), [])

    def test_line_numbers_and_crlf(self):
        text = "ok\r\n" + IPV4 + "\r\nfine\r\n" + MAC + " and " + IPV4 + "\n"
        self.assertEqual(scan_privacy(text), [
            (2, "ipv4-address"), (4, "ipv4-address"), (4, "mac-address")
        ])


if __name__ == "__main__":
    unittest.main()
