"""Tests for dora_roi.py. Run: python3 -m unittest -v test_dora_roi"""
import csv
import io
import json
import os
import shutil
import tempfile
import unittest
import urllib.error
from unittest import mock

import dora_roi as d

HERE = os.path.dirname(os.path.abspath(__file__))


def no_network(*a, **k):
    raise AssertionError("offline mode must not touch the network")


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def http_error(code, body=b"{}"):
    return urllib.error.HTTPError("https://api.specstream.ai", code, "x", {}, io.BytesIO(body))


class InputTests(unittest.TestCase):
    def test_normalize_domain(self):
        self.assertEqual(d.normalize_domain("https://www.Stripe.com/legal/subprocessors"), "stripe.com")
        self.assertEqual(d.normalize_domain("datadoghq.com"), "datadoghq.com")
        self.assertEqual(d.normalize_domain("# comment"), "")
        self.assertEqual(d.normalize_domain("localhost"), "")

    def test_read_vendors_header_and_dedupe(self):
        tmp = tempfile.mkdtemp()
        try:
            p = os.path.join(tmp, "v.csv")
            with open(p, "w") as fh:
                fh.write("name,website\nStripe,https://stripe.com\nStripe again,www.stripe.com\nDatadog,datadoghq.com\n")
            self.assertEqual(d.read_vendors(p), ["stripe.com", "datadoghq.com"])
            with open(p, "w") as fh:
                fh.write("stripe.com\nslack.com\n")
            self.assertEqual(d.read_vendors(p), ["stripe.com", "slack.com"])
        finally:
            shutil.rmtree(tmp)

    def test_idempotency_key_is_stable_and_short(self):
        k1 = d.idempotency_key("2026-12-03", "stripe.com")
        self.assertEqual(k1, d.idempotency_key("2026-12-03", "stripe.com"))
        self.assertNotEqual(k1, d.idempotency_key("2026-12-04", "stripe.com"))
        self.assertLessEqual(len(k1), 128)

    def test_neutralize(self):
        self.assertEqual(d.neutralize("=HYPERLINK(1)"), "'=HYPERLINK(1)")
        self.assertEqual(d.neutralize("-1"), "'-1")
        self.assertEqual(d.neutralize("Stripe"), "Stripe")


class OfflineSampleTests(unittest.TestCase):
    def setUp(self):
        self.out = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.out)

    def test_sample_has_20_vendors_in_live_api_shape(self):
        sample = d.load_sample()
        self.assertEqual(len(sample), 20)
        for dom, data in sample.items():
            self.assertTrue(data["ok"])
            self.assertEqual(data["templates"], ["B_05.01", "B_05.02"])
            self.assertEqual(data["subprocessors_count"], len(data["rows"]))
            self.assertEqual(tuple(data["columns"]), d.B0502_COLUMNS)
            for row in data["rows"]:
                self.assertEqual(row["provider_domain"], dom)
                self.assertEqual(row["subcontracting_rank"], 2)
                self.assertTrue(row["source_url"].startswith("http"))

    @mock.patch("urllib.request.urlopen", side_effect=no_network)
    def test_offline_run_writes_all_files_without_network(self, _):
        s = d.run(os.path.join(HERE, "vendors.csv"), self.out, offline=True, log=lambda *_: None)
        self.assertEqual(s["vendors_matched"], 20)
        self.assertEqual(s["charged_usd_estimate"], 0)
        for name in ("b_05_01_providers.csv", "b_05_02_supply_chain.csv", "concentration.csv", "summary.json"):
            self.assertTrue(os.path.exists(os.path.join(self.out, name)), name)
        b0502 = read_csv(os.path.join(self.out, "b_05_02_supply_chain.csv"))
        self.assertEqual(len(b0502), s["supply_chain_links"])
        self.assertEqual(list(b0502[0].keys()), list(d.B0502_COLUMNS))
        b0501 = read_csv(os.path.join(self.out, "b_05_01_providers.csv"))
        direct = [r for r in b0501 if r["chain_position"].startswith("direct")]
        subs = [r for r in b0501 if r["chain_position"].startswith("subcontractor")]
        self.assertEqual(len(direct), 20)
        self.assertEqual(len(subs), s["unique_fourth_parties"])
        for r in b0501:
            if r["identification_code"]:
                self.assertRegex(r["identification_code"], d._LEI_RE)
                self.assertEqual(r["type_of_code"], "LEI")

    @mock.patch("urllib.request.urlopen", side_effect=no_network)
    def test_subcontractors_carry_gleif_level_2_parent(self, _):
        d.run(os.path.join(HERE, "vendors.csv"), self.out, offline=True, log=lambda *_: None)
        b0501 = read_csv(os.path.join(self.out, "b_05_01_providers.csv"))
        parents = [r for r in b0501 if r["chain_position"].startswith("subcontractor") and r["ultimate_parent_lei"]]
        self.assertGreater(len(parents), 10)
        for r in parents:
            self.assertRegex(r["ultimate_parent_lei"], d._LEI_RE)
            self.assertNotEqual(r["ultimate_parent_lei"], r["identification_code"])

    @mock.patch("urllib.request.urlopen", side_effect=no_network)
    def test_concentration_is_ranked(self, _):
        s = d.run(os.path.join(HERE, "vendors.csv"), self.out, offline=True, log=lambda *_: None)
        top = s["top_concentration"]
        counts = [r["vendor_count"] for r in top]
        self.assertEqual(counts, sorted(counts, reverse=True))
        self.assertGreaterEqual(top[0]["vendor_count"], 5)
        self.assertEqual(top[0]["rank"], 1)
        self.assertEqual(len(top[0]["vendors"].split(";")), top[0]["vendor_count"])

    def test_unknown_vendor_is_listed_unmatched(self):
        p = os.path.join(self.out, "v.csv")
        with open(p, "w") as fh:
            fh.write("domain\nhackerone.com\nnot-a-tracked-vendor.example\n")
        s = d.run(p, os.path.join(self.out, "o"), offline=True, log=lambda *_: None)
        self.assertEqual(s["vendors_matched"], 1)
        self.assertEqual(s["vendors_unmatched"], ["not-a-tracked-vendor.example"])

    def test_cli_requires_key_or_offline(self):
        with mock.patch.dict(os.environ, {"SPECSTREAM_API_KEY": ""}):
            self.assertEqual(d.main([os.path.join(HERE, "vendors.csv"), "--api-key", ""]), 2)


class LiveFetchTests(unittest.TestCase):
    BODY = {"ok": True, "provider": {"provider_legal_name": "X"}, "subprocessors_count": 0, "rows": []}

    def test_request_carries_bearer_and_idempotency_key(self):
        seen = {}

        def opener(req, timeout):
            seen["url"] = req.full_url
            seen["headers"] = {k.lower(): v for k, v in req.header_items()}
            return FakeResp(json.dumps(self.BODY).encode())

        d.fetch_live("stripe.com", "sk_test", "run1", opener=opener)
        self.assertEqual(seen["url"], "https://api.specstream.ai/v1/data/dora/subprocessors?domain=stripe.com&format=json")
        self.assertEqual(seen["headers"]["authorization"], "Bearer sk_test")
        self.assertEqual(seen["headers"]["idempotency-key"], d.idempotency_key("run1", "stripe.com"))

    def test_404_and_422_mean_not_tracked(self):
        for code in (404, 422):
            def opener(req, timeout, code=code):
                raise http_error(code)
            self.assertIsNone(d.fetch_live("x.com", "k", "r", opener=opener))

    def test_401_and_402_stop_the_run(self):
        for code in (401, 402, 403):
            def opener(req, timeout, code=code):
                raise http_error(code, b'{"error": {"message": "nope"}}')
            with self.assertRaises(d.FatalApiError):
                d.fetch_live("x.com", "k", "r", opener=opener)

    def test_503_is_retried_with_the_same_key(self):
        keys = []

        def opener(req, timeout):
            keys.append(req.get_header("Idempotency-key"))
            if len(keys) < 3:
                raise http_error(503)
            return FakeResp(json.dumps(self.BODY).encode())

        self.assertEqual(d.fetch_live("x.com", "k", "r", opener=opener, sleep=lambda s: None), self.BODY)
        self.assertEqual(len(set(keys)), 1)
        self.assertEqual(len(keys), 3)


if __name__ == "__main__":
    unittest.main()
