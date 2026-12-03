#!/usr/bin/env python3
"""Build DORA Register of Information supply chain files from a list of SaaS vendors.

Reads vendors.csv (one vendor domain per row), looks up each vendor's subprocessors with
GLEIF LEIs from the SpecStream DORA API, and writes:

    b_05_01_providers.csv     every ICT provider in the chain, direct and subcontractor,
                              with LEI, legal name and ultimate parent LEI (template B_05.01)
    b_05_02_supply_chain.csv  one row per provider and subcontractor link, rank 2 (B_05.02)
    concentration.csv         which fourth parties sit behind the most of your vendors
    summary.json              counts, unmatched vendors and the concentration table

Templates per Commission Implementing Regulation (EU) 2024/2956, DORA Register of Information.

    python3 dora_roi.py vendors.csv --offline-sample          # bundled 20 vendor sample, no key
    SPECSTREAM_API_KEY=... python3 dora_roi.py vendors.csv    # live, $0.05 per vendor found

No dependencies beyond the Python 3.8+ standard library.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict

__version__ = "1.0.0"

API_BASE = "https://api.specstream.ai"
API_PATH = "/v1/data/dora/subprocessors"
HERE = os.path.dirname(os.path.abspath(__file__))
SAMPLE_PATH = os.path.join(HERE, "sample_responses.json")

B0502_COLUMNS = (
    "provider_domain", "provider_legal_name", "provider_lei", "provider_country",
    "ultimate_parent_lei", "subcontracting_rank", "subprocessor_name", "subprocessor_domain",
    "subprocessor_lei", "processing_countries", "service_scope", "source_url", "last_verified_utc",
)
B0501_COLUMNS = (
    "identification_code", "type_of_code", "legal_name", "domain", "country",
    "ultimate_parent_lei", "chain_position", "linked_vendors",
)
CONCENTRATION_COLUMNS = (
    "rank", "fourth_party", "lei", "vendor_count", "vendor_share_pct", "critical_ict_provider", "vendors",
)

# Providers that commonly carry systemic concentration risk for EU financial entities.
CRITICAL_PATTERNS = (
    "amazon", "aws", "microsoft", "azure", "google", "cloudflare", "akamai", "fastly",
    "oracle", "salesforce", "snowflake", "datadog", "mongodb", "okta", "auth0", "twilio",
    "sendgrid", "stripe", "adyen", "openai", "anthropic", "github", "atlassian", "sap",
    "ibm", "hetzner", "ovh", "digitalocean", "vercel", "heroku", "elastic", "new relic",
    "sentry", "zendesk", "hubspot", "slack",
)

FATAL_STATUSES = {400: "bad request", 401: "API key missing or not valid",
                  402: "credit used up, add credit at https://specstream.ai",
                  403: "this key may not call the DORA API"}
RETRY_STATUSES = {408, 425, 429, 500, 502, 503, 504}
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
_LEI_RE = re.compile(r"^[A-Z0-9]{18}[0-9]{2}$")


class FatalApiError(RuntimeError):
    pass


def neutralize(value) -> str:
    """Stop spreadsheet formula injection in a CSV cell."""
    s = "" if value is None else str(value)
    return "'" + s if s.startswith(_FORMULA_START) else s


def normalize_domain(raw: str) -> str:
    s = (raw or "").strip().lower()
    if not s or s.startswith("#"):
        return ""
    if "://" not in s:
        s = "http://" + s
    host = urllib.parse.urlsplit(s).hostname or ""
    host = host.strip(".")
    if host.startswith("www."):
        host = host[4:]
    return host if "." in host else ""


def read_vendors(path: str) -> list[str]:
    """Vendor domains from a CSV with a domain, vendor_domain, website or url column, or the first column."""
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.reader(fh))
    if not rows:
        return []
    header = [h.strip().lower() for h in rows[0]]
    col, body = 0, rows
    for name in ("domain", "vendor_domain", "website", "url", "homepage"):
        if name in header:
            col, body = header.index(name), rows[1:]
            break
    else:
        if not normalize_domain(rows[0][0] if rows[0] else ""):
            body = rows[1:]
    seen, out = set(), []
    for row in body:
        d = normalize_domain(row[col] if len(row) > col else "")
        if d and d not in seen:
            seen.add(d)
            out.append(d)
    return out


def idempotency_key(run_id: str, domain: str) -> str:
    """Same run and domain, same key: the API charges a retried lookup once."""
    return "dora-roi-" + hashlib.sha256(f"{run_id}|{domain}".encode()).hexdigest()[:48]


def fetch_live(domain: str, api_key: str, run_id: str, base: str = API_BASE,
               retries: int = 3, opener=None, sleep=time.sleep):
    """One vendor's JSON from the API, or None when no subprocessor list is tracked (not charged)."""
    opener = opener or urllib.request.urlopen
    url = base.rstrip("/") + API_PATH + "?" + urllib.parse.urlencode({"domain": domain, "format": "json"})
    req = urllib.request.Request(url, headers={
        "Authorization": "Bearer " + api_key,
        "Idempotency-Key": idempotency_key(run_id, domain),
        "Accept": "application/json",
        "User-Agent": "dora-roi-generator/" + __version__,
    })
    for attempt in range(retries + 1):
        try:
            with opener(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 422):
                exc.close()
                return None
            if exc.code in FATAL_STATUSES:
                detail = ""
                try:
                    detail = json.loads(exc.read().decode("utf-8")).get("error", {}).get("message", "")
                except Exception:
                    pass
                exc.close()
                raise FatalApiError(f"HTTP {exc.code}: {FATAL_STATUSES[exc.code]}. {detail}".strip())
            exc.close()
            if exc.code not in RETRY_STATUSES or attempt == retries:
                raise
        except urllib.error.URLError:
            if attempt == retries:
                raise
        sleep(min(2 ** attempt, 8))
    return None


def load_sample(path: str = SAMPLE_PATH) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)["vendors"]


def fourth_party_key(row: dict) -> str:
    return (row.get("subprocessor_lei") or "").strip() or (row.get("subprocessor_name") or "").strip().lower()


def is_critical(name: str) -> bool:
    n = (name or "").lower()
    return any(p in n for p in CRITICAL_PATTERNS)


def build_register(responses: dict) -> dict:
    """B_05.01, B_05.02 and concentration tables from {domain: api_json}."""
    b0502, providers, links = [], {}, defaultdict(set)
    for domain, data in responses.items():
        prov = data.get("provider") or {}
        lei = (prov.get("provider_lei") or "").strip()
        providers[("p", domain)] = {
            "identification_code": lei, "type_of_code": "LEI" if lei else "",
            "legal_name": prov.get("provider_legal_name") or domain, "domain": domain,
            "country": prov.get("provider_country") or "",
            "ultimate_parent_lei": prov.get("ultimate_parent_lei") or "",
            "chain_position": "direct ICT third party provider", "linked_vendors": "",
        }
        for row in data.get("rows") or []:
            b0502.append({c: row.get(c, "") for c in B0502_COLUMNS})
            key = fourth_party_key(row)
            if not key:
                continue
            links[key].add(domain)
            if ("s", key) not in providers:
                sub_lei = (row.get("subprocessor_lei") or "").strip()
                providers[("s", key)] = {
                    "identification_code": sub_lei, "type_of_code": "LEI" if sub_lei else "",
                    "legal_name": row.get("subprocessor_name") or "", "domain": row.get("subprocessor_domain") or "",
                    "country": row.get("subprocessor_lei_country") or "",
                    "ultimate_parent_lei": row.get("subprocessor_ultimate_parent_lei") or "",
                    "chain_position": "subcontractor (rank 2)", "linked_vendors": "",
                }
    for (kind, key), p in providers.items():
        if kind == "s":
            p["linked_vendors"] = len(links[key])
    total = len(responses) or 1
    conc = []
    for key, vendors in links.items():
        name = providers[("s", key)]["legal_name"]
        conc.append({
            "fourth_party": name, "lei": providers[("s", key)]["identification_code"],
            "vendor_count": len(vendors), "vendor_share_pct": round(100.0 * len(vendors) / total, 1),
            "critical_ict_provider": "yes" if is_critical(name) else "no",
            "vendors": ";".join(sorted(vendors)),
        })
    conc.sort(key=lambda r: (-r["vendor_count"], r["critical_ict_provider"] != "yes", r["fourth_party"].lower()))
    for i, r in enumerate(conc, 1):
        r["rank"] = i
    b0501 = sorted(providers.values(), key=lambda p: (p["chain_position"] != "direct ICT third party provider", p["legal_name"].lower()))
    return {"b0501": b0501, "b0502": b0502, "concentration": conc}


def write_csv(path: str, columns, rows) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(columns)
        for r in rows:
            w.writerow([neutralize(r.get(c, "")) for c in columns])


def run(vendors_csv: str, out_dir: str, *, offline: bool = False, api_key: str = "",
        run_id: str = "", base: str = API_BASE, opener=None, log=print) -> dict:
    domains = read_vendors(vendors_csv)
    if not domains:
        raise SystemExit(f"No vendor domains found in {vendors_csv}")
    run_id = run_id or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    sample = load_sample() if offline else None
    responses, unmatched = {}, []
    for d in domains:
        data = sample.get(d) if offline else fetch_live(d, api_key, run_id, base, opener=opener)
        if data and data.get("rows"):
            responses[d] = data
            log(f"  {d}: {len(data['rows'])} subprocessors")
        else:
            unmatched.append(d)
            log(f"  {d}: no subprocessor list tracked for this domain (not charged)")
    reg = build_register(responses)
    os.makedirs(out_dir, exist_ok=True)
    write_csv(os.path.join(out_dir, "b_05_01_providers.csv"), B0501_COLUMNS, reg["b0501"])
    write_csv(os.path.join(out_dir, "b_05_02_supply_chain.csv"), B0502_COLUMNS, reg["b0502"])
    write_csv(os.path.join(out_dir, "concentration.csv"), CONCENTRATION_COLUMNS, reg["concentration"])
    summary = {
        "tool": "dora-roi-generator", "version": __version__, "mode": "offline-sample" if offline else "live",
        "regulation": "EU 2024/2956", "templates": ["B_05.01", "B_05.02"], "run_id": run_id,
        "vendors_in": len(domains), "vendors_matched": len(responses), "vendors_unmatched": unmatched,
        "supply_chain_links": len(reg["b0502"]),
        "links_with_lei": sum(1 for r in reg["b0502"] if r.get("subprocessor_lei")),
        "unique_fourth_parties": len(reg["concentration"]),
        "charged_usd_estimate": 0 if offline else round(0.05 * len(responses), 2),
        "top_concentration": reg["concentration"][:15],
    }
    with open(os.path.join(out_dir, "summary.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2)
    return summary


def render_summary(s: dict, out_dir: str) -> str:
    lines = [
        "",
        f"{s['vendors_matched']} of {s['vendors_in']} vendors matched, {s['supply_chain_links']} supply chain links, "
        f"{s['links_with_lei']} with a GLEIF LEI, {s['unique_fourth_parties']} distinct fourth parties.",
        "",
        "Fourth party concentration (vendors that rely on each one):",
    ]
    for r in s["top_concentration"][:10]:
        flag = "  critical" if r["critical_ict_provider"] == "yes" else ""
        lines.append(f"  {r['vendor_count']:>3}  {r['vendor_share_pct']:>5}%  {r['fourth_party'][:44]:<44} {r['lei'] or '':<20}{flag}")
    lines += ["", f"Wrote {out_dir}/b_05_01_providers.csv, b_05_02_supply_chain.csv, concentration.csv, summary.json"]
    if s["mode"] == "offline-sample":
        lines.append("Offline sample. Run live on your own vendor list: https://specstream.ai/tools/dora-subprocessor-check")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="DORA Register of Information B_05.01 and B_05.02 files from a vendor list.")
    p.add_argument("vendors_csv", nargs="?", default=os.path.join(HERE, "vendors.csv"))
    p.add_argument("--out", default="roi_out", help="output folder (default roi_out)")
    p.add_argument("--offline-sample", action="store_true", help="use the bundled 20 vendor sample, no key, no network")
    p.add_argument("--api-key", default=os.environ.get("SPECSTREAM_API_KEY", ""), help="or set SPECSTREAM_API_KEY")
    p.add_argument("--run-id", default="", help="idempotency scope, default today's UTC date")
    p.add_argument("--base-url", default=os.environ.get("SPECSTREAM_API_BASE", API_BASE))
    p.add_argument("--json", action="store_true", help="print summary.json to stdout")
    p.add_argument("--version", action="version", version=__version__)
    a = p.parse_args(argv)
    if not a.offline_sample and not a.api_key:
        print("Set SPECSTREAM_API_KEY (sign up gives $2 free credit, no card: https://specstream.ai) "
              "or run with --offline-sample.", file=sys.stderr)
        return 2
    quiet = a.json
    try:
        s = run(a.vendors_csv, a.out, offline=a.offline_sample, api_key=a.api_key, run_id=a.run_id,
                base=a.base_url, log=(lambda *_: None) if quiet else (lambda m: print(m, file=sys.stderr)))
    except FatalApiError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    except (urllib.error.URLError, OSError) as exc:
        print(f"Could not reach the API: {exc}", file=sys.stderr)
        return 4
    sys.stdout.write(json.dumps(s, indent=2) + "\n" if quiet else render_summary(s, a.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
