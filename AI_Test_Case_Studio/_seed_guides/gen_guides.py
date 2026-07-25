import os
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.lib.enums import TA_LEFT
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, ListFlowable, ListItem
from reportlab.lib import colors

OUT_DIR = os.path.join(os.path.expanduser("~"), ".scout", "guide_docs")
os.makedirs(OUT_DIR, exist_ok=True)

styles = getSampleStyleSheet()
h1 = ParagraphStyle("h1c", parent=styles["Heading1"], textColor=colors.HexColor("#1F4E78"))
h2 = ParagraphStyle("h2c", parent=styles["Heading2"], textColor=colors.HexColor("#1F4E78"), spaceBefore=14)
body = ParagraphStyle("bodyc", parent=styles["BodyText"], fontSize=10.5, leading=15, spaceAfter=6)
bullet = ParagraphStyle("bulletc", parent=body, leftIndent=12)

def build_pdf(filename, title, sections):
    doc = SimpleDocTemplate(os.path.join(OUT_DIR, filename), pagesize=LETTER,
                             topMargin=0.8*inch, bottomMargin=0.8*inch,
                             leftMargin=0.8*inch, rightMargin=0.8*inch)
    story = [Paragraph(title, h1), Spacer(1, 10)]
    for heading, paras in sections:
        story.append(Paragraph(heading, h2))
        for p in paras:
            if isinstance(p, list):
                story.append(ListFlowable([ListItem(Paragraph(x, bullet)) for x in p],
                                           bulletType="bullet", start="circle"))
            else:
                story.append(Paragraph(p, body))
    doc.build(story)
    print("wrote", filename)

# 1. Feature guide
build_pdf("Scout_Feature_Guide.pdf", "Scout - Feature Guide", [
    ("Overview", ["Scout turns requirement documents, diagrams, Figma exports, and source code "
                  "into a knowledge graph, a requirement-level traceability matrix, and "
                  "categorized, exportable test cases. Bring your own AI provider key (BYOK) - "
                  "Anthropic Claude or OpenAI GPT."]),
    ("Generate Testcase", [
        "1. Output folder &amp; previous exports: choose where files are saved, or load a "
        "previous export from this project or from anywhere on disk.",
        "2. Upload source materials: drop BRD/FRD/TRD documents, Figma exports, architecture "
        "and sequence diagrams, and source code under their matching category.",
        "3. Generation settings: turn Knowledge Graph, Traceability Matrix, and Test Case "
        "Generation on or off (subject to what your admin has enabled for you). For test cases, "
        "pick categories and either set an exact count per category with the +/- stepper, or "
        "choose \"Let Scout decide the count\" so the AI sizes each category by complexity.",
        "Click Generate. Results appear below with download buttons for the knowledge graph "
        "diagram, the traceability matrix, and a versioned Excel workbook of test cases.",
    ]),
    ("AI vs Human", [
        "Compares test cases your team wrote by hand against what Scout generates for the same "
        "requirements. Upload your manual test cases (.xlsx/.csv/.docx) and pick a Scout-generated "
        "set (from this session or a previous export), then click Compare.",
        "The report shows what's covered by both, what's missing from the manual suite (with a "
        "qualitative production-impact assessment and severity), a coverage-by-category drift "
        "chart, anomaly notes, and concrete suggestions - downloadable as CSV.",
        "This feature is granted automatically for 24 hours after your account is activated. "
        "After that it needs to be re-granted by an admin under Admin Panel &gt; User Entitlements.",
    ]),
    ("Dashboard", ["Admins see registration and usage trends across the whole organization. "
                   "Regular users see their own upload/generation counts and their recent "
                   "summary reports."]),
    ("Bug Reporting", ["Log an issue you hit anywhere in Scout (summary, area, severity, "
                       "description). Admins triage and update status; you can see your own "
                       "report history."]),
    ("Billing", ["An estimated AI usage cost view (token-based, using a rate card) plus a "
                "plan/seats view. Admins can optionally connect a provider Admin API key for "
                "actual reported spend - see the Billing Guide for details."]),
    ("Jira Integration", ["Connect a Jira Cloud site to push generated test cases as issues, "
                          "and pull existing tickets in as reference requirements."]),
    ("Feedback Survey", ["Share feedback on Scout. Admins can amend the question set and "
                         "view/download responses; regular users can only fill in and submit."]),
    ("Settings", ["Bring your own API key here (Anthropic or OpenAI) and pick a model. It's "
                 "used only for this session's requests and is never written to disk."]),
])

# 2. Billing guide
build_pdf("Scout_Billing_Guide.pdf", "Scout - Billing Guide", [
    ("Plan &amp; seats", ["Scout itself has no separate license fee in this self-hosted BYOK "
                          "deployment. The Billing page shows an illustrative plan name and a "
                          "seat count based on how many accounts are approved."]),
    ("Estimated AI usage cost", [
        "Every AI call Scout makes (knowledge graph generation, requirement extraction, test "
        "case generation) is logged with its input/output token counts and converted to an "
        "estimated USD cost using a rate card maintained in the app.",
        "This is an ESTIMATE based on aggregated public pricing, not a live invoice - always "
        "verify against your provider's own billing dashboard before relying on it financially.",
        "Admins see organization-wide spend broken down by user and by model; regular users see "
        "only their own usage.",
    ]),
    ("Connecting real provider billing (optional)", [
        "For actual provider-reported spend instead of Scout's estimate, an admin can paste an "
        "organization Admin API key (Anthropic and/or OpenAI). This is a separate, elevated "
        "credential from the BYOK key used for generation - created by an Org Owner/Admin in the "
        "provider's console, not something most individual users will have.",
        "If no Admin key is configured, Billing simply shows the token-based estimate.",
    ]),
])

# 3. API keys guide
build_pdf("Scout_API_Keys_Guide.pdf", "Scout - API Keys Guide", [
    ("Anthropic (Claude) API key", [
        "Sign in at console.anthropic.com, open the API Keys section, and create a new key. "
        "Paste it into Scout's Settings page under AI Provider (BYOK).",
    ]),
    ("OpenAI (GPT) API key", [
        "Sign in at platform.openai.com/api-keys and create a new secret key. Paste it into "
        "Scout's Settings page after choosing OpenAI as the provider.",
    ]),
    ("Regular key vs. Admin key", [
        "The key you paste into Settings is a normal, per-user API key used only to make "
        "generation requests - it is never written to disk and is wiped on logout.",
        "The Billing page's optional \"real provider spend\" feature needs a different, elevated "
        "Admin API key created by whoever manages the organization's account in the provider's "
        "console (Anthropic Console or OpenAI's organization settings) - most individual users "
        "won't have one, and that's expected.",
    ]),
    ("Jira API token", ["Create one at id.atlassian.com/manage-profile/security/api-tokens, then "
                        "paste it into the Jira Integration page along with your site URL, "
                        "account email, and project key."]),
    ("Google Drive refresh token", [
        "Scout has no public redirect URL, so connecting Google Drive uses a one-time refresh "
        "token instead of a live sign-in popup: create an OAuth Client ID (Desktop app type) in "
        "Google Cloud Console, then use Google's OAuth 2.0 Playground "
        "(developers.google.com/oauthplayground) with the Sheets API scope to generate a refresh "
        "token, and paste it into the Survey page's Google Drive tab.",
    ]),
    ("Security notes", ["No API key, Admin key, or session data is ever cached to disk anywhere "
                        "in Scout - everything lives in memory for the duration of your session "
                        "and is cleared on logout. Only integration configuration you explicitly "
                        "save (SMTP, Jira, Google Drive, provider Admin keys) is stored locally "
                        "under ~/.scout on this machine, the same way a desktop app would."]),
])

# 4. Architecture / technical guide
build_pdf("Scout_Architecture_Guide.pdf", "Scout - Architecture &amp; Technical Guide", [
    ("High-level architecture", [
        "Scout is a single Streamlit application (Python) that runs locally in your browser via "
        "`streamlit run app.py`. There is no separate backend server or cloud database - "
        "everything runs on the machine where you start it.",
    ]),
    ("Module layout", [[
        "app.py - orchestrator: auth gate, sidebar/navigation, and the core upload -&gt; knowledge "
        "graph -&gt; traceability matrix -&gt; test case generation flow, plus the AI vs Human page.",
        "auth.py - registration, approvals, login/lockout, entitlements, billing/usage tracking, "
        "bug reports, summary reports, survey data, and integration config (Jira/Drive/Email).",
        "ui_theme.py - CSS/theme constants and the banner renderer.",
        "admin_panel.py, dashboard.py, billing.py, bugs.py, survey.py, gdrive.py, "
        "jira_integration.py, user_guide.py, releases.py - one page/feature per file, all "
        "imported by app.py.",
    ]]),
    ("Data storage", [
        "A local SQLite database at ~/.scout/scout_users.db holds users, audit/usage logs, "
        "feature requests, bug reports, summary reports, survey responses, and this guide's "
        "document metadata.",
        "Integration settings (SMTP, Jira, Google Drive, provider Admin keys, survey question "
        "config) live as small JSON files alongside it under ~/.scout.",
        "Generated Excel/knowledge-graph/traceability outputs are saved under the output folder "
        "you choose on the Generate Testcase page - never inside ~/.scout.",
    ]),
    ("Security posture", [
        "Your BYOK AI provider key and all session state live only in memory for that browser "
        "session and are wiped on logout - never written to disk.",
        "Passwords are bcrypt-hashed. Three consecutive failed logins deactivate the account "
        "(brute-force protection); an admin must reactivate it.",
        "The two fixed Admin identities are enforced at the code level in auth.py and can never "
        "be deactivated or deleted.",
    ]),
    ("Versioning policy", [
        "Version numbers follow major.minor.patch: the patch (rightmost) number bumps for small "
        "changes, the minor (middle) number for a meaningfully reworked feature, and the major "
        "(leftmost) number whenever a brand-new module/feature ships. See the Releases page for "
        "the full changelog.",
    ]),
])
