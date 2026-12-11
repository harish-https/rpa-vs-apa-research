# One-Page Glossary: Invoice Automation (API, RPA, APA)

## Core Concepts
- **RPA (Robotic Process Automation):** Deterministic, rule-based scripts or bots that automate UI actions (clicks, keystrokes, screen reads) following fixed workflows.
- **APA (Agentic Process Automation):** AI-agent automation where an LLM plans steps dynamically, interprets screens or tool outputs, and adapts to minor variations at runtime.
- **API Automation:** Direct machine-to-machine integration via structured endpoints (e.g., Tally XML over HTTP, REST/GraphQL) without driving a GUI.
- **Selector:** A locator expression (CSS, XPath, accessibility ID, or UI tree path) used by RPA tools to target a specific UI element.
- **Idempotency:** Property ensuring repeating the same request produces the same state without creating duplicate records (e.g., duplicate invoices).
- **Silent Failure:** An execution error that looks successful to the caller (e.g., HTTP 200 or no crash) while failing to post or posting corrupt data.
- **Human-in-the-Loop (HITL):** Workflow checkpoint requiring human review/approval before high-risk or low-confidence actions execute.

## RPA Tools
- **UiPath:** Enterprise RPA platform with studio designer, orchestrator, attended/unattended bots, and UI/API connectors.
- **Power Automate Desktop:** Microsoft desktop automation tool for Windows UI flows, Excel/file tasks, and M365 integration.
- **Robot Framework:** Open-source keyword-driven automation framework supporting web, desktop, and API test/process libraries.
- **Playwright:** Modern browser automation library with auto-waiting, reliable selectors, and headless/headed execution across Chromium/Firefox/WebKit.

## APA Tools
- **Claude Computer Use:** Anthropic capability allowing Claude to view screenshots and emit mouse/keyboard actions in a sandboxed desktop environment.
- **browser-use:** Open-source Python library connecting LLMs to Playwright for goal-driven web navigation and form filling.
- **Skyvern:** LLM + computer-vision browser agent that automates web workflows without brittle pre-written selectors.
- **UiPath / Automation Anywhere Agentic Products:** Enterprise agentic orchestration suites combining deterministic RPA bots, LLM reasoning, and governance guardrails.

> *Note: Always verify licence terms and current pricing on each vendor's official site before production adoption.*
