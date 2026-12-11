# Agency reference inputs

The public handoff uses six original, concise reference summaries linked to official Massachusetts sources. The application loads them by agency from `mass_assistant/docs/`. The public summaries preserve the routing, deployment, and simulated transaction workflow. They differ from the complete Markdown inputs loaded by the December 8, 2026 hosted build, so model answers and grounding evaluation results can differ.

The hashes below identify the exact Git blob contents at evaluated hosted source revision `28dcc5b`. They can be used to verify inputs from an authorized copy of that revision. The four larger reference files report source checks from November 18 through November 25, 2026. The evaluated CSS and RMV files lack comparable timestamps. The links point to current official pages and may change over time.

| Evaluated input under `mass_assistant/docs/` | SHA-256 | Official source |
| --- | --- | --- |
| `css.md` | `49f0b0fc41aff97f438eb7789008c4a53f364c04eca7b0c4ffcb26a76900e991` | [Child Support Services Division](https://www.mass.gov/orgs/child-support-services-division) |
| `dor.md` | `7bfb773269dce63673902842c7a57738b9f6170d457c1c809550804655451916` | [Department of Revenue](https://www.mass.gov/orgs/massachusetts-department-of-revenue) |
| `dta.md` | `2e4892af379f676b240a72c32db23fa9ec761e81450c67e284939cdad4e15045` | [Department of Transitional Assistance](https://www.mass.gov/orgs/department-of-transitional-assistance) |
| `dua.md` | `ae831f87e373354169cc0029e0e9ffe11a039e1b7a69313c59925753bec12297` | [Department of Unemployment Assistance](https://www.mass.gov/orgs/department-of-unemployment-assistance) |
| `masshealth.md` | `bc1babd4cfa09ad904abb01438e248adcf44d43283ad0029d1a33740ad503d81` | [MassHealth](https://www.mass.gov/orgs/masshealth) |
| `rmv.md` | `18fae162529f66e33fb7ae6f2f711d25cf0a9a190f8db583a73ba53086117db7` | [RMV renewal guidance](https://www.mass.gov/how-to/renew-your-real-or-standard-passenger-class-d-or-motorcycle-class-m-drivers-license) |

For an exact input comparison, use the archived references only in an authorized, isolated environment. Record the model ID, application revision, fixture version, and reference hashes for each evaluation. A new retrieval from Mass.gov represents a new source version.
