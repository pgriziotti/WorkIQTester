# Work IQ API Tester

Checks whether a user **without a Microsoft 365 Copilot license**, covered only by a **pay-as-you-go billing policy for Work IQ API**, can query Copilot (Work IQ) over their own data: mail, OneDrive documents, SharePoint sites and calendar. Works on any Microsoft 365 tenant.

> ⚠️ **Personal project. This is not an official Microsoft product and it is not supported.** Every question sent to Copilot consumes **Copilot Credits** on the tenant's billing policy.
>
> The tool's console messages are in Italian.

- **Python 3.9+**, standard library only: no `pip install`.
- Delegated sign-in with **device code**: you sign in in the browser as the user under test.
- Works on **any tenant**: the tenant is taken from the user's token.
- No secrets: the Entra app is a *public client*, and tokens stay in memory and are never written to disk.

## Contents

| File | Purpose |
|---|---|
| `workiq_tester.py` | The tester |
| `setup_tenant.ps1` / `setup_tenant.sh` | One-time tenant setup (Azure CLI) |

## Prerequisites

- Python 3.9+ (Windows: `winget install Python.Python.3.12`)
- Azure CLI, for setup only (Windows: `winget install Microsoft.AzureCLI`)
- An admin of the target tenant (Global Admin or Cloud Application Admin)
- A test user **without** a Microsoft 365 Copilot license

## 1. Prepare the tenant (once)

In the tenant's **Microsoft 365 admin center**, create a **pay-as-you-go** billing policy connected to the **Work IQ API** service and include the test user. Activation can take up to about 2 hours.

Then, as a tenant admin, run the setup script.

PowerShell:

```powershell
az login --tenant <tenant> --allow-no-subscriptions
.\setup_tenant.ps1 -Tenant contoso.onmicrosoft.com
```

Bash:

```bash
./setup_tenant.sh contoso.onmicrosoft.com
```

The script does four things:
1. It creates the Work IQ service principal (`fdcc1f02-fc51-4226-8753-f668596af7f7`) in the tenant.
2. It registers the public client app **Work IQ Tester** with the delegated permissions `WorkIQAgent.Ask`, `WorkIQ.Read` and Graph `User.Read`.
3. It grants admin consent.
4. It writes `workiq_tester.config.json` (tenant and client ID) next to the tester.

**One app for several tenants:** add `-MultiTenant` (`--multi` in bash). Then generate the consent link for each other tenant:

```bash
python workiq_tester.py --client-id <APP_ID> --tenant <target-tenant> --consent-url
```

## 2. Usage

### Interactive search (default)

```bash
python workiq_tester.py
```

On Windows you can also double-click the file. After sign-in, the tester checks the user's licenses and asks for a word (`Parola da cercare>`).

Copilot looks for the word in **mail**, **OneDrive documents** and **SharePoint sites**. For each result it returns:
- the title or subject, author and date;
- the text where the word appears;
- a link to the file;
- the cited **sources**.

The question is asked in natural language; no search APIs are used. Press Enter on an empty line to quit. The window stays open until you press Enter.

### Free chat with Copilot

```bash
python workiq_tester.py --chat        # REST Chat API (multi-turn, with sources)
python workiq_tester.py --chat mcp    # "ask" tool of the MCP server
```

Chat commands: `/nuova` starts a new conversation and `/esci` quits.

### Non-interactive test suite

```bash
python workiq_tester.py --tests licenze,rest,a2a,mcp-meta,mcp-data,mcp-ask
python workiq_tester.py --parola "budget" --sources mail,file --site https://contoso.sharepoint.com/sites/Sales
python workiq_tester.py --file "Proposal 2026"
```

| Test | Call | Consumes credits |
|---|---|---|
| `licenze` | Graph `/me/licenseDetails`: does the user have M365 Copilot? | no |
| `rest` | `POST /rest/conversations` + `/chat` | yes |
| `a2a` | `POST /a2a/` `SendMessage` | yes |
| `mcp-meta` | MCP `tools/list` + `search_paths` | usually no |
| `mcp-data` | MCP `fetch /me/events` | yes |
| `mcp-ask` | MCP `ask` | yes |
| `onedrive` (`--file`) | Finds a document in OneDrive | yes |
| `search` (`--parola`) | Asks Copilot where a word appears | yes |

### Options

| Option | Purpose |
|---|---|
| `--tenant` | Tenant ID or domain (default `organizations` = the user's tenant) |
| `--client-id` | App client ID (or env `WORKIQ_CLIENT_ID`, or the config file) |
| `--save-config` | Saves tenant and client ID to `workiq_tester.config.json` |
| `--consent-url` | Prints the admin consent link for `--tenant` |
| `--cerca` / `--chat [rest\|mcp]` | Interactive modes |
| `--parola`, `--sources`, `--site` | Word search through Copilot |
| `--file` | Document search in OneDrive |
| `--tests`, `--prompt`, `--tz` | Test suite, question, time zone |
| `--report` | JSON report file (default `workiq_test_report.json`) |
| `--no-pausa` | Does not wait for Enter at the end (useful in scripts) |

## 3. Reading the results

| Result | Meaning |
|---|---|
| `OK` | Work IQ answered with the user's data |
| `NON-TROVATO` | Work IQ answers but cannot find the word or file: access works |
| `BLOCCATO-LICENZA/BILLING` | *"The caller is not entitled…"*: the billing policy is not recognized |
| `NON-AUTORIZZATO` / `VIETATO` | Missing token or consent (401/403) |
| `THROTTLING/QUOTA` | Call or credit limit reached (429) |
| `ERRORE-xxx` | Other HTTP errors |

A typical pattern is **`mcp-meta` OK but `mcp-data`/`ask` BLOCKED**. It means sign-in and consent are fine, but the PAYG entitlement is not (yet) recognized. Check the policy, the user's membership and the propagation time.

If the user has a Copilot license, the tester reports it. In that case the test does not prove PAYG-only access.

### Common sign-in errors

| Code | Cause |
|---|---|
| AADSTS700016 | App not present in the tenant: run the setup or grant consent |
| AADSTS65001 | Admin consent missing |
| AADSTS650052 / 500011 | Work IQ service principal missing in the tenant |
| AADSTS7000218 | "Allow public client flows" not enabled on the app |
| AADSTS50020 / 90002 | Wrong user or tenant |
| AADSTS53003 / 50076 | Tenant Conditional Access or MFA |

## Privacy

- `workiq_tester.config.json` contains the tenant ID and client ID.
- `workiq_test_report.json` contains the user, the tenant and **the text of Copilot's answers**, so excerpts of mail and documents.

Both are excluded by `.gitignore`. **Do not publish them.**

## References

- [Microsoft 365 Copilot extensibility – Microsoft Learn](https://learn.microsoft.com/microsoft-365-copilot/extensibility/)

## License

[MIT](LICENSE)
