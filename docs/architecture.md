# Browser demo architecture

We built one resident workflow end to end. Public questions are available in guest mode, and the license-renewal workflow adds a signed-in resident, a saved proposal, a confirmation step, and a simulated receipt. The six specialists cover agency guidance. The RMV is the agency with a simulated transaction.

```mermaid
flowchart LR
    Browser["Resident browser"] --> Proxy["Caddy HTTPS"]
    Proxy --> Web["Python web service"]
    Web --> Graph["LangGraph API"]
    Graph --> Coordinator["Deep Agents coordinator"]
    Coordinator --> Specialists["Six agency specialists"]
    Specialists --> Guidance["Agency reference material"]
    Specialists --> RMV["RMV tools and Python service"]
    Web --> DB[("PostgreSQL")]
    RMV --> DB
```

## How a request moves through the system

1. **Public guidance.** The website creates a visitor session and maps it to a conversation. The coordinator routes agency questions to a specialist with bundled guidance drawn from Massachusetts agency pages. Guests can use this path without signing in.
2. **Resident identity.** The website checks the demo account and binds the resident to the current conversation. Protected tools resolve the signed-in resident through that session. The RMV service checks ownership and applies the simulated eligibility rules to the stored license.
3. **Draft and approval.** The RMV service saves the proposed renewal with its fee, delivery method, expiration date, and a hash of the proposal. The website presents those fields in an approval card. On approval, the backend checks the resident, the saved draft, and its hash before LangGraph resumes execution.
4. **Receipt or denial.** A successful renewal updates the synthetic license and creates one receipt. Retrying a completed renewal can return the existing receipt. A lookup for a different resident's license returns a denial and records it in the audit log.

## Where to read the code

| Component | Files |
| --- | --- |
| Browser UI, session, and approval card | [Web service and static files](../mass_assistant/web/) |
| Coordinator and agency specialists | [Agent graph](../mass_assistant/agent.py), [specialist prompts](../mass_assistant/prompts/), [agency references](../mass_assistant/docs/) |
| RMV permissions, eligibility, and renewal writes | [RMV tools](../mass_assistant/tools/rmv_tools.py), [RMV service](../mass_assistant/sql/service.py), [eligibility rules](../mass_assistant/sql/eligibility.py) |
| Database and synthetic records | [Schema and seed files](../mass_assistant/sql/) |
| Deployment and verification | [Browser setup](setup.md), [tests](../tests/), [evaluation catalogue](../evals/) |

The hosted demo uses Docker Compose and an HTTPS reverse proxy. The website handles visitor access and forwards conversations to the private LangGraph service. PostgreSQL stores synthetic accounts, license records, drafts, approvals, receipts, and audit events. The hosted application uses the OpenAI model configuration from the release evaluation. Local operators can also configure an Ollama model.
