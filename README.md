# Work IQ API Tester

Checks whether a user **without a Microsoft 365 Copilot license**, covered only by a **Copilot Credits spending policy (pay-as-you-go) for Work IQ API**, can query Copilot (Work IQ) over their own data: mail, OneDrive documents, SharePoint sites and calendar. Works on any Microsoft 365 tenant.

> ⚠️ **Personal project. This is not an official Microsoft product and it is not supported.** Every question sent to Copilot consumes **Copilot Credits** on the tenant's spending policy.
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
- An **Azure subscription** in the same tenant, used as the billing method for Copilot Credits
- Admins of the target tenant:
  - **Global Administrator** or **Billing Administrator** for usage-based billing and spending policies;
  - **Global Administrator** for the one-time Work IQ enablement and the app consent.
- A test user **without** a Microsoft 365 Copilot license, in a security group

## 1. Prepare the tenant (once)

The setup has three parts:
1. **Billing**: turn on usage-based billing for Copilot Credits and create a spending policy that covers the test user and Work IQ API.
2. **Work IQ enablement**: create the Work IQ service principal in the tenant.
3. **Entra app**: register the app the tester signs in with.

Parts 2 and 3 are automated by `setup_tenant.ps1` / `setup_tenant.sh`. Part 1 is done by hand in the Microsoft 365 admin center.

> **Billing policy or spending policy?** Work IQ API is **not** billed through the classic *pay-as-you-go billing policies* (Copilot > Billing & usage > Pay-as-you-go services). Those are used for Copilot Chat, SharePoint agents and the Retrieval API. Work IQ API, Cowork and the other services paid with Copilot Credits are managed in **Copilot > Cost Management** with **spending policies**. See [Microsoft Copilot pay-as-you-go service overview](https://learn.microsoft.com/en-us/copilot/plan/pay-as-you-go-overview), which points to Cost Management for Work IQ API.

### 1.1 Turn on usage-based billing (Copilot Credits)

**Requirements**
- The **Global administrator** or **Billing administrator** role, to activate billing and create spending policies.
- An **Azure subscription** in the same tenant. You can also create one during setup.

**Steps**
1. Sign in to the [Microsoft 365 admin center](https://admin.microsoft.com) and go to **Copilot > Cost Management**.
2. Select **Get Started**. The **Activate the default spending policy for your organization** panel opens.
3. **Billing method**: pick the Azure subscription that pay-as-you-go usage is charged to. If you have prepaid Copilot Credits (pre-purchase plan or capacity packs), they are used first.
4. **Monthly spending limit**: choose **Don't limit monthly spending** or **Limit monthly spending**. For a test tenant, a per-user monthly limit is also a good idea.
5. **Alerts**: choose who receives email notifications and at which threshold.
6. Leave **Auto-apply new services** on, or review it. Then activate the policy.

Reference: [Set up usage-based billing for Copilot Credits](https://learn.microsoft.com/en-us/copilot/implement/usage-based-billing-copilot-credits-setup)

### 1.2 Limit Work IQ API to the test user (recommended)

The default spending policy applies to the whole tenant. To test only on a specific user:

1. In **Microsoft Entra ID**, create a **security group**, for example `WorkIQ-Test`, and add the test user. Spending policies can target specific users **only through security groups**.
2. In **Copilot > Cost Management**, open the **Configuration** tab and select **+ Add spending policy**.
3. **Scope**: choose **Identity**, switch to **Specific groups** and select the group.
4. **Agents and services**: tick **Work IQ API**.
5. **Limits and alerts**: set a monthly limit for the policy and per user. Microsoft currently recommends **at least 2,000 credits per user per month**.
6. **Billing method**: keep the default or pick another Azure subscription.
7. Select **Create spending policy**. The policy starts applying to the covered users immediately.

If a user is in more than one policy for the same service, the system applies the policy with the highest per-user limit; policies are not combined.

Reference: [Managing AI experiences enabled by usage-based billing](https://learn.microsoft.com/en-us/copilot/implement/usage-based-billing-manage-copilot-credits)

### 1.3 Enable Work IQ and register the tester app

Sign in with Azure CLI as a tenant admin (Global Administrator for the one-time Work IQ setup), then run the setup script.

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
1. It creates the Work IQ service principal (`fdcc1f02-fc51-4226-8753-f668596af7f7`) in the tenant, the same as `az ad sp create --id fdcc1f02-fc51-4226-8753-f668596af7f7` in the official guide.
2. It registers the public client app **Work IQ Tester** with the delegated permissions `WorkIQAgent.Ask`, `WorkIQ.Read` and Graph `User.Read`.
3. It grants admin consent.
4. It writes `workiq_tester.config.json` (tenant and client ID) next to the tester.

Reference: [Enable your tenant for Work IQ](https://learn.microsoft.com/en-us/microsoft-365/copilot/extensibility/work-iq/enable-work-iq)

**One app for several tenants:** add `-MultiTenant` (`--multi` in bash). Then generate the consent link for each other tenant:

```bash
python workiq_tester.py --client-id <APP_ID> --tenant <target-tenant> --consent-url
```

### 1.4 Check before testing

- The test user has **no** Microsoft 365 Copilot license. The tester checks this anyway.
- The test user is in the group targeted by the spending policy, and the policy includes **Work IQ API**.
- Allow some time after creating or changing the policy before the first test.
- Credits used by the test show up in **Copilot > Cost Management**.
- To see why a user can or cannot consume a service, the [Copilot Cost Management API](https://learn.microsoft.com/en-us/microsoft-365/copilot/extensibility/api/admin-settings/cost-management/overview) (beta) exposes the user's per-service balance and access decision.

> **Why this test matters.** In the list of [services managed by usage-based billing](https://learn.microsoft.com/en-us/copilot/plan/usage-based-billing-overview-copilot-credits), Cowork and other services are marked *"Copilot license required"*, while **Work IQ API** is not. However, the [Copilot Developer Camp Work IQ lab](https://microsoft.github.io/copilot-camp/pages/work-iq/01-work-iq-setup-and-cli/) lists a Microsoft 365 Copilot license as a prerequisite, and a [Microsoft Q&A thread](https://learn.microsoft.com/en-us/answers/questions/5980345) reports a PAYG-only user getting *"The caller is not entitled to use this tool"*. This tester gives a direct answer for a specific tenant and user.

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

A typical pattern is **`mcp-meta` OK but `mcp-data`/`ask` BLOCKED**. It means sign-in and consent are fine, but the PAYG entitlement is not (yet) recognized. Check the spending policy (Work IQ API selected), the user's security group membership and the propagation time.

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

Billing (Copilot Credits)
- [Understand usage-based billing and cost management for Copilot Credits](https://learn.microsoft.com/en-us/copilot/plan/usage-based-billing-overview-copilot-credits)
- [Set up usage-based billing for Copilot Credits](https://learn.microsoft.com/en-us/copilot/implement/usage-based-billing-copilot-credits-setup)
- [Managing AI experiences enabled by usage-based billing (spending policies)](https://learn.microsoft.com/en-us/copilot/implement/usage-based-billing-manage-copilot-credits)
- [Microsoft 365 Copilot Cost Management API overview (beta)](https://learn.microsoft.com/en-us/microsoft-365/copilot/extensibility/api/admin-settings/cost-management/overview)
- [Microsoft Copilot pay-as-you-go service overview](https://learn.microsoft.com/en-us/copilot/plan/pay-as-you-go-overview) (classic billing policies, not used for Work IQ API)

Work IQ
- [Enable your tenant for Work IQ](https://learn.microsoft.com/en-us/microsoft-365/copilot/extensibility/work-iq/enable-work-iq)
- [Copilot Developer Camp – Work IQ setup and consumption via CLI](https://microsoft.github.io/copilot-camp/pages/work-iq/01-work-iq-setup-and-cli/)
- [Microsoft Q&A – PAYG user without Copilot license, "not entitled"](https://learn.microsoft.com/en-us/answers/questions/5980345)

## License

[MIT](LICENSE)
