# DORA Register of Information generator

[![SpecStream Authority](https://api.specstream.ai/v1/badge/authority?domain=specstream.ai)](https://specstream.ai/tools/backlink-checker?domain=specstream.ai)

Turn a list of SaaS vendors into the supply chain part of your **DORA Register of Information**: templates **B_05.01** (ICT third party providers) and **B_05.02** (ICT service supply chains), per Commission Implementing Regulation (EU) 2024/2956, with every provider and subcontractor identified by its **GLEIF LEI**.

You give it `vendors.csv`. It returns, for every vendor, the subprocessors that vendor publishes on its own subprocessor page, matched to the legal entity in the GLEIF register (Level 1 LEI and legal name, and the Level 2 ultimate parent LEI where GLEIF holds one), with the source URL of each link. Then it shows which fourth parties sit behind the most of your vendors, which is the concentration question supervisors ask first.

One Python file. No dependencies, no install.

## Run it in ten seconds, no key

```bash
git clone https://github.com/Specstreamai/dora-roi-generator
cd dora-roi-generator
python3 dora_roi.py vendors.csv --offline-sample
```

```text

20 of 20 vendors matched, 180 supply chain links, 180 with a GLEIF LEI, 113 distinct fourth parties.

Fourth party concentration (vendors that rely on each one):
    9   45.0%  SALESFORCE, INC.                             RCGZFPDMRW58VJ54VR07  critical
    8   40.0%  MICROSOFT CORPORATION                        INR2EJN1ERAN0W5ZP974  critical
    6   30.0%  GOOGLE LLC                                   7ZW8QJWVPR4P1J1KQY45  critical
    6   30.0%  TWILIO INC.                                  5493004W8TRGD63APX93  critical
    5   25.0%  AMAZON WEB SERVICES, INC.                    2549000I2PRQGGIGCA75  critical
    5   25.0%  ANTHROPIC, PBC                               984500B6DEB8CEBC4Z70  critical
    4   20.0%  OPENAI GLOBAL, LLC                           2549007Z729LE3G6JG37  critical
    4   20.0%  SNOWFLAKE INC.                               254900CJNSY1K7T53Z16  critical
    3   15.0%  CLOUDFLARE, INC.                             5493007DY18BGNLDWU14  critical
    3   15.0%  SLACK TECHNOLOGIES, INC.                     549300VIZRB02KN4IJ45  critical

Wrote roi_out/b_05_01_providers.csv, b_05_02_supply_chain.csv, concentration.csv, summary.json
Offline sample. Run live on your own vendor list: https://specstream.ai/tools/dora-subprocessor-check
```

The bundled sample is 20 real vendors and 180 links read from their public subprocessor pages, taken from the open dataset below.

## Run it on your own vendors

```bash
export SPECSTREAM_API_KEY=...        # sign up at specstream.ai, $2 free credit, no card
python3 dora_roi.py my_vendors.csv --out roi_2026
```

`my_vendors.csv` needs one column named `domain`, `vendor_domain`, `website` or `url` (or vendor domains in the first column). Full URLs and `www.` are fine and duplicates are dropped.

Each vendor is one call to the SpecStream DORA API at **$0.05 a lookup**. A vendor whose subprocessor list we do not track comes back as not found and is not charged; a key that is missing, not valid or out of credit stops the run with a clear message. Every call sends an `Idempotency-Key` built from the run and the domain, so a retried call is charged once. Pass `--run-id` to set that scope yourself.

## What you get

| File | Contents |
| --- | --- |
| `b_05_01_providers.csv` | every ICT provider in the chain, direct vendors and their subcontractors, with LEI, type of code, legal name, country and GLEIF Level 2 ultimate parent LEI |
| `b_05_02_supply_chain.csv` | one row per vendor and subcontractor link, subcontracting rank 2, processing countries, service scope, source URL and the date it was last read |
| `concentration.csv` | each fourth party ranked by how many of your vendors rely on it, with share and a flag for systemic ICT providers |
| `summary.json` | counts, unmatched vendors and the top of the concentration table |

The live API returns each vendor's own LEI and its ultimate parent LEI, and each subcontractor's LEI. The offline sample also carries each subcontractor's country and Level 2 ultimate parent LEI from the open dataset, so you can see the full parent chain (for example a payments subcontractor and the group that owns it).

Every cell is written safe for Excel (no formula injection). Join the files to the rest of your register on LEI.

## The API underneath

```bash
curl -H "Authorization: Bearer $SPECSTREAM_API_KEY" \
     -H "Idempotency-Key: my-run-stripe" \
     "https://api.specstream.ai/v1/data/dora/subprocessors?domain=stripe.com&format=json"
```

`format=json` returns `provider`, `subprocessors_count` and `rows[]`. `format=roi_csv` returns the B_05.02 rows as a CSV file ready to load.

## More

1. Check up to 25 vendors in the browser, free: **https://specstream.ai/tools/dora-subprocessor-check**
2. Get told when a vendor adds or changes a subprocessor: **https://specstream.ai/subprocessor-monitor**
3. The open dataset, 10,000 SaaS and subprocessor pairs with GLEIF LEIs: [GitHub](https://github.com/Specstreamai/eu-dora-saas-subprocessors-lei), [Hugging Face](https://huggingface.co/datasets/SpecStreamAI/eu-dora-saas-subprocessors-lei), [Kaggle](https://www.kaggle.com/datasets/specstream/eu-dora-saas-subprocessors-lei)

## Free tools and the MCP server

In the browser, no signup:

* [Google CSE migrator](https://specstream.ai/tools/google-cse-migrator): run a Custom Search query on the drop in endpoint in the browser.
* [Backlink checker](https://specstream.ai/tools/backlink-checker): authority, rank, referring domains and anchors for any domain.
* [Token tax calculator](https://specstream.ai/tools/token-tax-calculator): how many tokens a search reply puts in front of your model, and what that costs. Measured script and results: [web-search-api-benchmarks/token-tax](https://github.com/Specstreamai/web-search-api-benchmarks/tree/main/token-tax).
* [Domain profile, stripe.com](https://specstream.ai/data/domain/stripe.com): the public page for one domain, with its authority, referring domains, rank and top backlinks.

For agents:

* MCP server: `https://api.specstream.ai/mcp` (Streamable HTTP, Bearer key or OAuth) gives an agent the same calls. Setup for each client: [specstream.ai/docs/mcp](https://specstream.ai/docs/mcp).

## Tests

```bash
python3 -m unittest -v test_dora_roi
```

The suite checks input parsing, LEI format, idempotency keys, formula safe cells, the concentration ranking, retries on 503 with the same key, that 401, 402 and 403 stop the run, and that offline mode never opens a network connection.

## License

MIT. Made by [SpecStream](https://specstream.ai), the live web data engine.
