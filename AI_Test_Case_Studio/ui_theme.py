"""UI theme module for Scout: CSS (post-login enterprise indigo/white theme, and pre-login
auth-screen theme) plus the small decorative SVG/markup constants and the post-login banner
renderer. Split out of app.py; imported by app.py at startup.

v2 palette (2026-07): replaced the original navy/amber-sidebar look with a flat, white,
indigo-accented "enterprise SaaS" system (indigo primary, slate-gray text, white sidebar,
rounded-square icon tiles, colored status pills) modeled after modern dev-tool dashboards -
see the design-system tokens in :root below for the full palette."""
import streamlit as st
import altair as alt

CUSTOM_CSS = """
<style>
/* ============================================================================================
   DESIGN SYSTEM - a small set of shared tokens plus base typography/button/card polish, layered
   UNDER the many specific, `!important`-qualified rules below (sidebar tiles, the AI vs Human
   tile, the stepper, etc.) - those are all more specific and keep winning exactly where they need
   something different; this just raises the baseline everywhere else so the app reads as one
   consistent, professionally designed product instead of a patchwork of one-off tweaks. */
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap');

:root {
    --scout-primary:#4F46E5; --scout-primary-dark:#4338CA; --scout-primary-light:#EEF2FF;
    --scout-accent:#10B981; --scout-text:#0F172A; --scout-text-muted:#64748B;
    --scout-border:#E5E7EB; --scout-radius:8px; --scout-radius-lg:12px;
    --scout-shadow-sm:0 1px 2px rgba(15,23,42,0.06);
    --scout-shadow-md:0 4px 12px rgba(15,23,42,0.08);
    --scout-sidebar-bg:#FFFFFF; --scout-page-bg:#F8FAFC;
}
html, body, [class*="css"], .stMarkdown, .stText, p, span, div, button, input, textarea, select,
label, li, [data-testid="stMetricValue"], [data-testid="stMetricLabel"] {
    font-family:'Inter', -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial,
                sans-serif !important;
}
/* The broad font-family override above also matches Streamlit's own icon glyphs (expander
   chevrons, select-box arrows, sidebar icons, etc.), which are plain <span> elements rendered
   via ligature text in a dedicated icon font (Material Symbols). Forcing those spans into Inter
   makes the ligature text show up as literal readable words ("keyboard_arrow_right" and similar)
   instead of turning into a small icon glyph - the raw text then overlaps whatever label sits
   next to it. Restore the icon font specifically for those elements so this can't happen. */
[data-testid="stIconMaterial"], [data-testid="stIconMaterial"] * {
    font-family:'Material Symbols Rounded' !important;
}
/* Typography standard for the whole app: ONE small body size (14px). Bold is reserved for page/
   section titles and for specific labeled items or topics called out inline (anything marked up
   as **bold**/<b>/<strong> - e.g. a field name like "Company:" preceding its value, or a row's
   primary label); the rest of the running text stays at regular weight (400), so bold text reads
   as a clear visual signal rather than being sprinkled everywhere. These are plain (non-!important)
   rules so the few intentional exceptions below - which use more specific selectors - still win
   the cascade without needing !important themselves. */
h1, h2, h3, h4, h5, h6 { font-weight:700; letter-spacing:-0.01em; color:var(--scout-text); }
strong, b { font-weight:700; }
div[data-testid="stAppViewContainer"] { background:var(--scout-page-bg); }

/* Buttons: flat, minimal-shadow, indigo primary - the "enterprise tool" look favors quiet
   buttons with a clear but restrained primary/secondary distinction over heavy drop shadows.
   Regular weight everywhere (not bold) per the app-wide typography standard above. */
.stButton button, div[data-testid="stFormSubmitButton"] button, div[data-testid="stDownloadButton"] button {
    border-radius:var(--scout-radius) !important;
    transition:background-color 0.12s ease-out, border-color 0.12s ease-out !important;
    font-weight:400 !important; font-size:14px !important; box-shadow:none !important;
}
.stButton button:hover, div[data-testid="stFormSubmitButton"] button:hover,
div[data-testid="stDownloadButton"] button:hover {
    box-shadow:var(--scout-shadow-sm);
}
.stButton button[kind="primary"], div[data-testid="stFormSubmitButton"] button[kind="primary"] {
    background:var(--scout-primary) !important; border-color:var(--scout-primary) !important;
}
.stButton button[kind="primary"]:hover, div[data-testid="stFormSubmitButton"] button[kind="primary"]:hover {
    background:var(--scout-primary-dark) !important; border-color:var(--scout-primary-dark) !important;
}

/* Cards: a soft, shallow shadow plus a crisp border - applies to the bordered output/upload/
   settings boxes and every expander, so bordered content blocks read consistently across pages. */
div[class*="st-key-box_output"], div[class*="st-key-box_upload"], div[class*="st-key-box_settings"],
div[data-testid="stExpander"], div[data-testid="stVerticalBlockBorderWrapper"] {
    box-shadow:var(--scout-shadow-sm); border-color:var(--scout-border) !important;
    border-radius:var(--scout-radius-lg) !important;
}

/* Stat cards: Streamlit's native st.metric (used on Dashboard and elsewhere) restyled into the
   white bordered "stat tile" look of the reference enterprise dashboard - no page-level Python
   changes required, since every st.metric call shares this one DOM shape. */
div[data-testid="stMetric"] {
    background:#FFFFFF; border:1px solid var(--scout-border); border-radius:var(--scout-radius-lg);
    padding:16px 18px 14px; box-shadow:var(--scout-shadow-sm);
}
div[data-testid="stMetricLabel"] p { color:var(--scout-text-muted) !important; font-size:14px !important; font-weight:400 !important; }
div[data-testid="stMetricValue"] { color:var(--scout-text) !important; font-size:24px !important; font-weight:600 !important; }
div[data-testid="stMetricDelta"] { font-size:12px !important; }

/* Dataframes/tables: crisp border + radius so tables read as a bordered card, matching the rest
   of the app instead of Streamlit's bare default. */
div[data-testid="stDataFrame"] { border:1px solid var(--scout-border); border-radius:var(--scout-radius-lg); overflow:hidden; }

/* Status pills - shared utility classes any page can use for badge-style status text
   (e.g. f'<span class="pill pill-green">Approved</span>'). */
.pill {
    display:inline-block; padding:2px 10px; border-radius:999px; font-size:11px; font-weight:600;
    line-height:1.7;
}
.pill-green { background:#DCFCE7; color:#166534; }
.pill-amber { background:#FEF3C7; color:#92400E; }
.pill-red { background:#FEE2E2; color:#991B1B; }
.pill-blue { background:#DBEAFE; color:#1E40AF; }
.pill-indigo { background:var(--scout-primary-light); color:var(--scout-primary); }
.pill-gray { background:#F1F5F9; color:#475569; }

/* Inputs: consistent rounded corners and a visible, on-brand focus ring instead of the browser
   default blue outline. */
div[data-testid="stTextInput"] input, div[data-testid="stTextArea"] textarea,
div[data-baseweb="select"] > div, div[data-testid="stNumberInput"] input {
    border-radius:8px !important;
}
div[data-testid="stTextInput"] input:focus, div[data-testid="stTextArea"] textarea:focus {
    border-color:var(--scout-primary) !important;
    box-shadow:0 0 0 3px rgba(79,70,229,0.15) !important;
}

/* Search bars: every search-style text input in the app uses a placeholder starting with
   "Search" (by convention, enforced at each call site) - this attribute selector restyles all of
   them consistently into a large, pill-shaped bar (matching the reference design: generous height,
   fully rounded corners, light border, muted placeholder) without needing a bespoke CSS key per
   page. Pair it with a plain bordered button (Streamlit's default "secondary" button already
   looks right) to its right, as in the reference. */
div[data-testid="stTextInput"] input[placeholder^="Search"] {
    border-radius:10px !important; border-color:var(--scout-border) !important;
    padding:10px 16px !important; font-size:14px !important; height:44px !important;
}
div[data-testid="stTextInput"] input[placeholder^="Search"]::placeholder { color:#94A3B8 !important; }

/* Hide Streamlit's default header chrome (Deploy button, main menu) so the Scout banner sits
   right at the top of the page instead of leaving a big empty gap above it - but WITHOUT zeroing
   the header's own height to 0, which broke something else: when the sidebar is collapsed, its
   "expand again" arrow re-parents into this same header bar, absolutely/flex-centered relative to
   the header's own box. A 0-height header centers that arrow at roughly -14px to +14px - mostly
   ABOVE the visible page, which is exactly why collapsing the sidebar left no visible, clickable
   way to bring it back. Keeping a small (not zero) header height gives that arrow a normal box to
   center inside, so it renders fully on-screen and clickable, while still being far shorter than
   Streamlit's default (which is what caused the original big-gap complaint) and still hiding the
   Deploy/menu buttons that live in the same bar. */
header[data-testid="stHeader"] { height:2rem; min-height:2rem; background:transparent; }
header[data-testid="stHeader"] [data-testid="stToolbarActions"],
header[data-testid="stHeader"] [data-testid="stAppDeployButton"],
header[data-testid="stHeader"] span[data-testid="stMainMenu"] {
    visibility:hidden;
}
/* Streamlit renamed its main-content wrapper's class from ".main" to ".stMain" /
   "stMainBlockContainer" in a later release, which silently broke the old ".main .block-container"
   selector below (it just stopped matching anything, so Streamlit's much larger default top
   padding came back and left a big empty gap above the banner). Targeting the data-testid directly
   is more version-stable than nested class names, so that's the primary rule now; the old selector
   is kept too since it's harmless if it doesn't match and still helps on older Streamlit versions. */
div[data-testid="stMainBlockContainer"] { padding-top:0.6rem !important; }
div[data-testid="stAppViewContainer"] .main .block-container { padding-top:0.6rem !important; }

/* Top page header - a slim, flat enterprise toolbar (icon + title + one-line description) instead
   of the old gradient hero card: white background, a single thin bottom border, no drop shadow or
   decorative shapes. This is the one banner shown at the top of every page. */
.tcs-banner {
    background:#FFFFFF; padding:14px 20px; border-bottom:1px solid var(--scout-border);
    margin:0 -1rem 18px; position:relative;
}
.tcs-banner h1 {
    /* This is the one place the Scout wordmark repeats at the top of every page (matching the
       sidebar brand mark) - kept bold as one of only two intentional bold exceptions in the whole
       app (the other being the sidebar brand name and the Log out button). */
    color:var(--scout-text); font-size:18px; font-weight:700; margin:0; position:relative;
    display:flex; align-items:center; gap:10px;
}
.tcs-banner p { color:var(--scout-text-muted); font-size:14px; font-weight:400; margin:4px 0 0 46px; position:relative; }
.tcs-banner-icon {
    width:32px; height:32px; border-radius:8px; flex-shrink:0;
    background:var(--scout-primary);
    display:inline-flex; align-items:center; justify-content:center;
    overflow:hidden;
}
.tcs-banner-icon svg { width:20px; height:20px; }
/* Same gear-spin / spark-pulse animation as the pre-login icon, so the Scout icon is dynamic
   everywhere it appears (this SVG markup is shared - AUTH_ICON_SVG - but AUTH_CSS is not loaded
   post-login, so these keyframes/classes need their own copy here too). */
@keyframes qe-spin { from { transform:rotate(0deg); } to { transform:rotate(360deg); } }
@keyframes qe-pulse { 0%, 100% { opacity:1; transform:scale(1); } 50% { opacity:0.35; transform:scale(1.2); } }
.qe-gear { transform-box:fill-box; transform-origin:center; animation:qe-spin 9s linear infinite; }
.qe-spark { transform-box:fill-box; transform-origin:center; animation:qe-pulse 1.8s ease-in-out infinite; }
.tcs-section {
    font-size:17px; font-weight:700; color:var(--scout-text); letter-spacing:-0.01em;
    margin:22px 0 10px; padding-bottom:7px; border-bottom:1px solid var(--scout-border);
}
/* Applied (alongside tcs-section) to the one heading at the very top of each page - it now IS
   that page's title, replacing the old repeated "Scout" banner (see render_light_theme_and_banner
   below) - a little larger and with no top margin so it reads as a true page heading. */
.tcs-page-title { font-size:22px; margin-top:4px; }

/* Sidebar - white background with a thin right border, matching the flat enterprise look
   (replaces the old amber/tan fill). */
section[data-testid="stSidebar"] {
    background-color:var(--scout-sidebar-bg); border-right:1px solid var(--scout-border);
}
/* Streamlit reserves its own header row at the top of the sidebar for the "collapse" (<<) control
   (data-testid stSidebarHeader) - that, plus the padding-top this file used to add on top of it,
   is what was showing up as a large empty gap above the Scout brand mark. Shrink that reserved
   row down to just enough for the collapse icon, and drop the extra top padding entirely so the
   brand mark sits right at the top. */
section[data-testid="stSidebar"] > div { padding-top:0; }
section[data-testid="stSidebar"] div[data-testid="stSidebarHeader"] {
    min-height:0 !important; height:auto !important; padding:6px 8px 0 !important;
}
/* Streamlit's default sidebar layout puts a large flex gap (~1rem) between every element - each
   nav button, markdown header, and gated tile is its own element, so that default gap alone was
   responsible for most of the excess whitespace between nav rows. The gap actually lives on the
   stSidebarUserContent flex container itself (not a nested stVerticalBlock), so it has to be
   overridden there directly, alongside the (redundant but harmless) nested-block rule below in
   case a given Streamlit build applies it one level down instead. Tightened to a compact,
   list-like spacing rather than the airy default. */
section[data-testid="stSidebar"] div[data-testid="stSidebarUserContent"] { gap:0.3rem !important; }
section[data-testid="stSidebar"] div[data-testid="stVerticalBlock"] { gap:0.3rem !important; }
section[data-testid="stSidebar"] div[data-testid="stElementContainer"] { margin-bottom:0 !important; }

/* Small brand mark at the very top of the sidebar (icon + wordmark), echoing the top-left logo
   of the header bar in the reference design. */
.sb-brand {
    display:flex; align-items:center; gap:10px; padding:2px 4px 14px; margin-bottom:6px;
    border-bottom:1px solid var(--scout-border);
}
.sb-brand-icon {
    width:30px; height:30px; border-radius:8px; background:var(--scout-primary);
    display:flex; align-items:center; justify-content:center; flex-shrink:0; overflow:hidden;
}
.sb-brand-icon svg { width:18px; height:18px; }
/* Intentional bold exception #1: the Scout name itself. */
.sb-brand-name { font-size:16px; font-weight:800; color:var(--scout-text); letter-spacing:-0.01em; }

/* Bottom-centred version/author credit - a real fixed bar (not bare floating text) so page
   content never scrolls up underneath/over it, on every screen (pre- and post-login alike). */
.app-footer-credit {
    position:fixed; left:0; right:0; bottom:0; width:100%;
    background:#FFFFFF; border-top:1px solid #EEF0F3;
    padding:6px 0; font-size:11px; color:#9CA3AF; z-index:9999; text-align:center;
}
div[data-testid="stMainBlockContainer"] { padding-bottom:34px; }
div[data-testid="stAppViewContainer"] .main .block-container { padding-bottom:34px; }
.app-version-footer {
    font-size:11px; color:#CBD5E1; text-align:center; margin-top:10px;
}
.saved-path {
    display:block; width:100%; font-size:11px; color:#9CA3AF; white-space:nowrap;
    overflow:hidden; text-overflow:ellipsis; margin-top:2px; direction:ltr; text-align:left;
}
.saved-path code {
    color:#9CA3AF; background:transparent; padding:0; font-size:11px; white-space:nowrap;
}

/* Curved bordered boxes around the output-folder, upload-materials, and generation-settings
   sections, so all three read as consistent "cards" on the page */
div[class*="st-key-box_output"], div[class*="st-key-box_upload"], div[class*="st-key-box_settings"] {
    border-radius:var(--scout-radius-lg) !important; border-color:var(--scout-border) !important;
    padding:14px 18px 16px !important; margin-bottom:12px !important;
    overflow:visible;
}

.upload-card { text-align:center; padding: 0 2px; }
.upload-icon { font-size: 20px; line-height: 1.1; }
.upload-label { font-weight: 400; font-size: 11px; margin: 2px 0 4px; line-height:1.2; min-height:26px; }

/* Compact file-upload dropzones so all 7 categories fit on one row without scrolling */
section[data-testid="stFileUploaderDropzone"] {
    padding: 6px 4px !important; min-height:0 !important;
}
section[data-testid="stFileUploaderDropzone"] button {
    font-size: 11px !important; padding: 2px 8px !important; min-height:0 !important;
}
section[data-testid="stFileUploaderDropzone"] div small { display:none; }
section[data-testid="stFileUploaderDropzone"] svg { width:16px !important; height:16px !important; }
section[data-testid="stFileUploaderDropzone"] div[data-testid="stFileUploaderDropzoneInstructions"] span {
    font-size: 10px !important;
}

/* Indigo-tinted styling for the categories multiselect and all radio button groups */
div[data-testid="stMultiSelect"] > div > div {
    background-color: var(--scout-primary-light) !important;
    border-radius: 8px;
}
div[data-testid="stMultiSelect"] span[data-baseweb="tag"] {
    background-color: #C7D2FE !important;
    color: #312E81 !important;
}

/* Compact "Test categories to generate" selector - smaller chips, laid out left-to-right,
   wrapping only when the row genuinely runs out of room, instead of stacking full-width. */
div[class*="st-key-cat_select"] div[data-testid="stMultiSelect"] > div > div {
    flex-wrap: wrap; gap: 3px;
}
div[class*="st-key-cat_select"] span[data-baseweb="tag"] {
    font-size: 10px !important; min-height: 20px !important; height: 20px !important;
    padding: 0 4px !important; margin: 1px 2px 1px 0 !important; max-width: 100%;
}
div[class*="st-key-cat_select"] span[data-baseweb="tag"] span { font-size: 10px !important; }
div[class*="st-key-cat_select"] div[data-baseweb="select"] { min-height: 0 !important; }
div[data-testid="stRadio"] {
    background-color: var(--scout-primary-light);
    padding: 10px 14px;
    border-radius: 8px;
}
input[type="radio"] { accent-color: var(--scout-primary); }

/* Sidebar: nav section headers - small, gray, uppercase, tightly tracked, matching the reference
   "MAIN" / "RUN & MANAGE" group labels. Margins kept small so section groups read as a compact
   list rather than leaving large gaps between modules. */
.sb-nav-header {
    font-size:11px; font-weight:600; text-transform:uppercase; letter-spacing:0.06em;
    color:#94A3B8; margin:10px 10px 8px; position:relative; z-index:1;
}
section[data-testid="stSidebar"] div[data-testid="stSidebarUserContent"] {
    display:flex; flex-direction:column; min-height:100vh;
}
.sb-spacer { flex:1 1 auto; }

/* User identity card, right under the brand mark at the TOP of the sidebar - avatar initial +
   name + role pill + email, in a quiet bordered card instead of bare stacked text. */
.sb-user-card {
    display:flex; align-items:center; gap:10px; padding:10px 10px; margin:10px 2px 12px;
    border:1px solid var(--scout-border); border-radius:var(--scout-radius-lg); background:#FFFFFF;
}
.sb-avatar {
    width:34px; height:34px; border-radius:50%; background:var(--scout-primary);
    color:#FFFFFF; font-weight:600; font-size:14px; flex-shrink:0;
    display:flex; align-items:center; justify-content:center;
}
.sb-user-meta { min-width:0; }
.sb-welcome { font-size:14px; font-weight:500; color:var(--scout-text); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.sb-email { font-size:11px; color:var(--scout-text-muted); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.sb-role-badge {
    display:inline-block; margin-top:3px; padding:1px 8px; border-radius:12px;
    background:var(--scout-primary-light); color:var(--scout-primary); font-size:10px; font-weight:600;
}
.sb-login-time { font-size:10px; color:#CBD5E1; margin:3px 0 0; }

/* Nav tiles: flat list items, not colored boxes - active page gets a light indigo fill + indigo
   text via Streamlit's own primary/secondary button "kind" (already toggled in app.py based on
   nav_choice); inactive items are transparent with a quiet hover. This is the single biggest
   visual change from the old amber-sidebar look. */
section[data-testid="stSidebar"] div[class*="st-key-nav_"] { margin-bottom:2px; }
section[data-testid="stSidebar"] .stButton button {
    border:none !important; background:transparent !important; box-shadow:none !important;
    justify-content:flex-start !important; text-align:left !important; font-weight:400 !important;
    font-size:14px !important; color:#334155 !important; padding:8px 10px !important;
    border-radius:8px !important;
}
section[data-testid="stSidebar"] .stButton button:hover {
    background:#F1F5F9 !important; color:var(--scout-text) !important;
}
section[data-testid="stSidebar"] .stButton button[kind="primary"] {
    background:var(--scout-primary-light) !important; color:var(--scout-primary) !important;
}
section[data-testid="stSidebar"] .stButton button[kind="primary"]:hover {
    background:var(--scout-primary-light) !important; color:var(--scout-primary) !important;
}
section[data-testid="stSidebar"] .stButton button p { font-weight:400 !important; font-size:14px !important; }

/* Gated ("AI Powered Quality") tiles: entitled tiles render with no box at all now (identical
   flat look to ungated nav items, set via `border=False` at the call site in app.py) - only the
   not-yet-entitled ("off") state keeps a bordered card, styled as a quiet, muted/locked tile with
   a small "Activate"/"Pending" affordance rather than the old solid-gray box. */
section[data-testid="stSidebar"] div[class*="st-key-navbox_"] {
    padding:0 !important; margin-bottom:2px !important; margin-top:4px !important;
    border-radius:8px !important; position:relative; z-index:0;
}
section[data-testid="stSidebar"] div[class*="st-key-navbox_off_"] {
    background:#F8FAFC !important; border-color:var(--scout-border) !important; padding:2px !important;
}
section[data-testid="stSidebar"] div[class*="st-key-navbox_off_"] .stButton button {
    color:#94A3B8 !important;
}

/* AI vs Human trial tile: a quiet indigo-to-violet gradient pill with a single small pulsing dot,
   not the previous giant dark-blue/pink-sparkle treatment - enough to catch the eye without
   breaking the flat, restrained aesthetic used everywhere else. */
section[data-testid="stSidebar"] div[class*="st-key-navbox_on_blink_"] {
    background:linear-gradient(135deg,#EEF2FF 0%,#F5F3FF 100%) !important;
    border-color:#C7D2FE !important; padding:2px !important; position:relative; overflow:hidden;
}
section[data-testid="stSidebar"] div[class*="st-key-navbox_on_blink_"] .stButton button {
    color:var(--scout-primary) !important;
}
section[data-testid="stSidebar"] div[class*="st-key-navbox_on_blink_"]::after {
    content:""; position:absolute; top:9px; right:10px; width:6px; height:6px; border-radius:50%;
    background:#818CF8; animation: sb-dot-pulse 1.6s ease-in-out infinite;
}
@keyframes sb-dot-pulse {
    0%, 100% { opacity:1; box-shadow:0 0 0 0 rgba(129,140,248,0.5); }
    50% { opacity:0.6; box-shadow:0 0 0 5px rgba(129,140,248,0); }
}
/* Intentional bold exception #2: Log out is the only button in the whole app kept bold, so it
   reads as a distinct, deliberate action at the bottom of the sidebar. */
.st-key-logout_wrap button {
    border:1px solid var(--scout-border) !important; background:#FFFFFF !important;
    color:#475569 !important; font-weight:700 !important; font-size:14px !important;
    justify-content:center !important;
}
.st-key-logout_wrap button p { font-weight:700 !important; font-size:14px !important; }
.st-key-logout_wrap button:hover { background:#F8FAFC !important; border-color:#CBD5E1 !important; }

/* Test-case-count stepper (+/-): a large, high-contrast glyph so the "+"/"-" is always clearly
   visible regardless of the button's default size in a narrow, stretched column - semibold, not
   bold, per the app-wide "nothing bold except the brand name and Log out" standard. */
.st-key-cases_inc button, .st-key-cases_dec button {
    font-size:20px !important; font-weight:600 !important; color:#1F2937 !important;
    line-height:1 !important; padding-top:2px !important; padding-bottom:2px !important;
}
.st-key-cases_inc button p, .st-key-cases_dec button p {
    font-size:20px !important; font-weight:600 !important; color:#1F2937 !important;
}
</style>
"""
# The login/registration theme below is scoped to the pre-login screen only: it's injected
# instead of (not alongside) the app's normal light theme, and only while auth_logged_in is falsy.
# Same indigo brand accent as the main app (was a separate violet/lavender palette before) so the
# login screen and the logged-in product now read as one consistent brand.
AUTH_CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap');
html, body, [class*="css"], .stMarkdown, p, span, div, button, input, textarea, select, label {
    font-family:'Inter', -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial,
                sans-serif !important;
}
[data-testid="stIconMaterial"], [data-testid="stIconMaterial"] * {
    font-family:'Material Symbols Rounded' !important;
}
/* Same "nothing bold except the Scout name" typography standard as the post-login CUSTOM_CSS -
   duplicated here since AUTH_CSS replaces (not layers on top of) CUSTOM_CSS while logged out. */
h1, h2, h3, h4, h5, h6 { font-weight:600; }
strong, b { font-weight:600; }
/* The login screen used to lock the whole viewport with overflow:hidden so the short login card
   never scrolled - but the Register tab has many more fields than Login (name, email, two
   password boxes, company, country/phone, role, purpose), and on anything shorter than a tall
   desktop monitor that content is taller than 100vh. With hard overflow:hidden the extra fields
   (including the submit button) were simply clipped off with no way to scroll down to them, and
   on some trackpads the rubber-band/momentum scroll could shove the tab bar itself off the top
   with no way to scroll back up to reach it either. Allow normal vertical scrolling instead - the
   short Login tab still looks identical (nothing to scroll), and the taller Register tab is now
   fully reachable end to end, tab bar included. */
html, body { overflow-y:auto !important; height:100% !important; }
div[data-testid="stAppViewContainer"] {
    min-height:100vh !important; overflow-y:auto !important;
}
div[data-testid="stAppViewContainer"], div[data-testid="stHeader"] {
    background:#F8FAFC !important;
}
/* Same Streamlit-version class-rename issue as CUSTOM_CSS above (".main" -> ".stMain") - the
   data-testid selector is the reliable one; the class-based selector is kept as a harmless
   fallback for older Streamlit versions. */
div[data-testid="stMainBlockContainer"] {
    padding-top:0.6rem !important; padding-bottom:34px; max-width:600px;
    overflow-y:visible;
}
div[data-testid="stAppViewContainer"] .main .block-container {
    padding-top:0.6rem !important; padding-bottom:34px; max-width:600px;
    overflow-y:visible;
}
/* Keep any flash message (logout/login-error notice) compact so it doesn't push the form
   below the fold. */
div[data-testid="stAlert"] { padding:4px 12px !important; margin-bottom:4px !important; }
div[data-testid="stAlert"] p { font-size:12px !important; margin:0 !important; }
/* Bottom-centred version/author credit on the login screen too - same fixed bar treatment as
   the post-login pages (AUTH_CSS is injected instead of CUSTOM_CSS while logged out, so this
   class needs its own copy of the rule here). */
.app-footer-credit {
    position:fixed; left:0; right:0; bottom:0; width:100%;
    background:#FFFFFF; border-top:1px solid #EEF0F3;
    padding:6px 0; font-size:11px; color:#9CA3AF; z-index:9999; text-align:center;
}
.auth-bg-decor { position:fixed; inset:0; z-index:0; pointer-events:none; }
.auth-hero { max-width:480px; margin:4px auto 0; text-align:center; position:relative; z-index:1; }
.auth-hero .auth-icon {
    width:52px; height:52px; margin:0 auto 10px; border-radius:14px;
    background:#4F46E5;
    display:flex; align-items:center; justify-content:center;
    box-shadow:0 8px 24px rgba(79,70,229,0.35);
    overflow:hidden;
}
@keyframes qe-spin { from { transform:rotate(0deg); } to { transform:rotate(360deg); } }
@keyframes qe-pulse { 0%, 100% { opacity:1; transform:scale(1); } 50% { opacity:0.35; transform:scale(1.2); } }
.qe-gear { transform-box:fill-box; transform-origin:center; animation:qe-spin 9s linear infinite; }
.qe-spark { transform-box:fill-box; transform-origin:center; animation:qe-pulse 1.8s ease-in-out infinite; }
/* Intentional bold exception: the Scout name/tagline on the login screen, matching the sidebar
   brand mark and the in-app banner - the only three places bold text is used in the app. */
.auth-hero h1 { color:#0F172A; font-size:20px; font-weight:800; margin:0 0 2px; }
.auth-hero p { color:#64748B; font-size:14px; font-weight:400; margin:0 0 10px; }
.auth-footer { max-width:480px; margin:10px auto 0; text-align:center; color:#94A3B8; font-size:12px;
    position:relative; z-index:1; }
div[data-testid="stTabs"] { position:relative; z-index:1; }

/* "Book an appointment" call-to-action: a gently zooming/pulsing amber button, fixed to the
   bottom-center of the page (above the version/author footer bar) so it reads as a persistent
   call-to-action rather than just another link buried in the login form's flow. Pauses on hover
   so it's not distracting while someone's actually about to click it. */
@keyframes appt-zoom {
    0%, 100% { transform:scale(1); box-shadow:0 4px 14px rgba(245,158,11,0.35); }
    50% { transform:scale(1.07); box-shadow:0 6px 22px rgba(245,158,11,0.6); }
}
div.st-key-book_appt_wrap {
    position:fixed !important; left:50%; bottom:44px; transform:translateX(-50%);
    z-index:9998; width:auto !important;
}
.st-key-book_appt_wrap button {
    background:linear-gradient(135deg,#FBBF24,#F59E0B) !important;
    border:none !important; color:#1F2937 !important; font-weight:600 !important;
    font-size:14px !important; animation:appt-zoom 1.6s ease-in-out infinite;
    white-space:nowrap; padding-left:20px !important; padding-right:20px !important;
}
.st-key-book_appt_wrap button:hover {
    animation-play-state:paused; transform:scale(1.07);
    background:linear-gradient(135deg,#F59E0B,#FBBF24) !important;
}
.st-key-book_appt_wrap button p { color:#1F2937 !important; font-weight:600 !important; font-size:14px !important; }

div[data-testid="stForm"], div[data-testid="stVerticalBlockBorderWrapper"] {
    background:#FFFFFF !important; border:1px solid #E5E7EB !important; border-radius:16px !important;
    box-shadow:0 6px 24px rgba(15,23,42,0.06) !important;
}
div[data-testid="stTabs"] { max-width:480px; margin:0 auto; }
div[data-testid="stTabs"] button[data-baseweb="tab"] { color:#94A3B8; font-weight:400; font-size:14px; padding:8px 16px; }
div[data-testid="stTabs"] button[aria-selected="true"] { color:#4F46E5 !important; border-bottom-color:#6366F1 !important; }
div[data-testid="stTabs"] div[data-baseweb="tab-highlight"] { background-color:#6366F1 !important; }
div[data-testid="stTabs"] div[data-baseweb="tab-panel"] {
    background:#FFFFFF; border:1px solid #E5E7EB; border-top:none; border-radius:0 0 16px 16px;
    padding:16px 24px 18px;
}
div[data-testid="stTabs"] label p { color:#374151 !important; font-size:14px; font-weight:400; }
div[data-testid="stTabs"] input, div[data-testid="stTabs"] textarea,
div[data-testid="stTabs"] div[data-baseweb="select"] > div {
    background:#F8FAFC !important; color:#0F172A !important; border:1px solid #E2E8F0 !important;
    border-radius:8px !important;
}
div[data-testid="stTabs"] .stButton button {
    background:#4F46E5 !important; color:#FFFFFF !important; border:1px solid #4F46E5 !important;
    border-radius:8px !important; font-weight:500 !important; font-size:14px !important; box-shadow:none !important;
}
div[data-testid="stTabs"] .stButton button:hover { background:#4338CA !important; border-color:#4338CA !important; }
div[data-testid="stTabs"] .stButton button[kind="primary"] {
    background:#4F46E5 !important; color:#FFFFFF !important; border:none !important;
}
div[data-testid="stTabs"] .stButton button[kind="primary"]:hover { background:#4338CA !important; }
div[data-testid="stTabs"] .stCaption, div[data-testid="stTabs"] small { color:#94A3B8 !important; }
</style>
"""
def render_light_theme_and_banner():
    """Applies the app-wide CSS. No longer prints the generic "Scout" banner here - each page now
    shows its OWN title (icon + feature name, styled via .tcs-section.tcs-page-title) as the first
    thing at the top of its content instead, right below the top project toolbar; the Scout brand
    mark still lives in the sidebar (and now doubles as a click-to-home button there)."""
    st.markdown(CUSTOM_CSS, unsafe_allow_html=True)


# A faint, full-page decoration evoking AI (circuit nodes/lines), Quality (checkmarks,
# magnifier) and Engineering (gear rims) - low-opacity so it never competes with the form.
AUTH_BG_DECOR = """
<div class="auth-bg-decor">
<svg viewBox="0 0 1200 800" preserveAspectRatio="xMidYMid slice" xmlns="http://www.w3.org/2000/svg">
  <g stroke="#6366F1" stroke-width="2" fill="none" opacity="0.25">
    <path d="M80,120 L180,120 L180,200 L260,200"/>
    <path d="M1000,600 L920,600 L920,520 L840,520"/>
    <path d="M950,110 L1050,110 L1050,50"/>
  </g>
  <g fill="#6366F1" opacity="0.25">
    <circle cx="80" cy="120" r="5"/><circle cx="180" cy="200" r="5"/><circle cx="260" cy="200" r="5"/>
    <circle cx="1000" cy="600" r="5"/><circle cx="840" cy="520" r="5"/>
    <circle cx="950" cy="110" r="5"/><circle cx="1050" cy="50" r="5"/>
  </g>
  <circle cx="140" cy="650" r="46" fill="none" stroke="#10B981" stroke-width="10" stroke-dasharray="10 9" opacity="0.22"/>
  <circle cx="1110" cy="230" r="34" fill="none" stroke="#10B981" stroke-width="8" stroke-dasharray="8 7" opacity="0.22"/>
  <path d="M1080,700 L1100,720 L1140,670" stroke="#6366F1" stroke-width="6" fill="none"
        stroke-linecap="round" stroke-linejoin="round" opacity="0.22"/>
  <path d="M60,420 L78,438 L112,398" stroke="#10B981" stroke-width="6" fill="none"
        stroke-linecap="round" stroke-linejoin="round" opacity="0.22"/>
  <circle cx="1030" cy="380" r="26" fill="none" stroke="#6366F1" stroke-width="5" opacity="0.22"/>
  <line x1="1050" y1="400" x2="1074" y2="424" stroke="#6366F1" stroke-width="5" stroke-linecap="round" opacity="0.22"/>
</svg>
</div>
"""
AUTH_ICON_SVG = """
<svg width="34" height="34" viewBox="0 0 64 64" xmlns="http://www.w3.org/2000/svg" overflow="visible">
  <g class="qe-gear">
    <circle cx="30" cy="30" r="19" fill="none" stroke="#FFFFFF" stroke-width="6" stroke-dasharray="6 5"/>
    <circle cx="30" cy="30" r="9" fill="#FFFFFF"/>
  </g>
  <g class="qe-spark">
    <circle cx="50" cy="13" r="3" fill="#FFFFFF"/>
    <circle cx="58" cy="20" r="2" fill="#FFFFFF"/>
    <circle cx="46" cy="6" r="2" fill="#FFFFFF"/>
    <line x1="50" y1="13" x2="58" y2="20" stroke="#FFFFFF" stroke-width="1.5"/>
    <line x1="50" y1="13" x2="46" y2="6" stroke="#FFFFFF" stroke-width="1.5"/>
  </g>
  <circle cx="49" cy="49" r="11" fill="#4F46E5"/>
  <path d="M44 49 L48 53 L55 45" stroke="#FFFFFF" stroke-width="2.5" fill="none"
        stroke-linecap="round" stroke-linejoin="round"/>
</svg>
"""


def render_slim_bar_chart(df, color="#4F46E5", bar_size=14, height=260):
    """v5.9.5: replaces every st.bar_chart(...) call in this app. Streamlit's built-in bar_chart
    draws bars that fill nearly the whole width allotted to each category - fine for a handful of
    dense data-science plots, but blocky and dated next to the rest of Scout's flat, slim, "classy"
    design system (per direct user feedback on the Dashboard's "Users by company"/"Users by
    persona" charts). st.bar_chart has no reliable, version-safe "bar width" argument to shrink
    that - it's a thin wrapper that renders as an SVG Vega-Lite chart, not individually-styled DOM
    nodes, so a plain CSS override on top of it isn't reliable either.
    Altair is what st.bar_chart uses internally and ships as a hard Streamlit dependency (bundled
    with every Streamlit install, not a new/optional package), so building the chart directly with
    it gives an explicit, fixed pixel bar width with no version-compatibility risk, while looking
    close enough to the original in every other respect (same rotated category labels, same
    hover tooltip, same auto-scaled axis) that this is a drop-in replacement, not a redesign.
    `df` must be indexed by category with exactly one data column - the same shape every
    st.bar_chart(df, color=...) call in this codebase already uses."""
    plot_df = df.reset_index()
    x_col, y_col = plot_df.columns[0], plot_df.columns[1]
    chart = (
        alt.Chart(plot_df)
        .mark_bar(size=bar_size, cornerRadiusTopLeft=3, cornerRadiusTopRight=3, color=color)
        .encode(
            x=alt.X(f"{x_col}:N", title=None, sort=None,
                    axis=alt.Axis(labelAngle=-45, labelColor="#64748B", tickColor="#E2E8F0")),
            y=alt.Y(f"{y_col}:Q", title=None,
                    axis=alt.Axis(labelColor="#64748B", tickColor="#E2E8F0", gridColor="#F1F5F9")),
            tooltip=[x_col, y_col],
        )
        .configure_view(strokeWidth=0)
        .properties(height=height)
    )
    st.altair_chart(chart, use_container_width=True)
