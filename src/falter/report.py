"""Render local run results as a standalone, escaped HTML report.

The page is an inspection record: findings are nonconformance reports, checks are numbered
characteristics, and every summary points back into the raw evidence it came from. It is
script-free and offline under a strict CSP because it renders untrusted scan data.
"""

import difflib
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jinja2 import Environment
from markupsafe import Markup

from falter.artifacts import load_documents, read_json
from falter.models import Outcome

# Display order (problems first), label, tone and drawn mark for every outcome. Status is
# always carried by the mark and the word, never by colour alone.
_OUTCOMES: dict[str, tuple[str, str, str]] = {
    Outcome.FAIL: ("Fail", "ncr", "cross"),
    Outcome.HARNESS_ERROR: ("Harness error", "ncr", "box"),
    Outcome.INCONCLUSIVE: ("Inconclusive", "warn", "ring"),
    Outcome.BLOCKED: ("Blocked", "warn", "slash"),
    Outcome.ADVISORY: ("Advisory", "info", "diamond"),
    Outcome.UNSUPPORTED: ("Unsupported", "muted", "dash"),
    Outcome.NOT_APPLICABLE: ("Not applicable", "muted", "dot"),
    Outcome.PASS: ("Pass", "ok", "tick"),
}
_ORDER = list(_OUTCOMES)
_OPEN = {Outcome.FAIL, Outcome.HARNESS_ERROR}
_STAMPS = {
    0: ("ok", "Conforming", "Gate passed"),
    1: ("ncr", "Nonconforming", "Gate failed"),
    2: ("warn", "Incomplete", "No gate verdict"),
}
_SEVERITY = {"critical": "ncr", "high": "ncr", "medium": "warn", "low": "info"}
_SEVERITY_LEVEL = {"low": 1, "medium": 2, "high": 3, "critical": 4}
_CHECK_REFERENCE = re.compile(r"result\.json#/checks/(\d+)")
_DIFF_LINES = 400
# Character-level marking costs up to the product of the two lengths, so long or repetitive
# values from a bundle could stall rendering. Above these the differing span is marked whole.
_PAIR_WORK = 20_000
_REPORT_WORK = 5_000_000
# A finding repeats its check's message; the full text stays in the check list it links to.
_FINDING_MESSAGE_CHARS = 600

# Drawn marks on one 16px grid, referenced with <use>.
_MARKS = """<svg width="0" height="0" style="position:absolute" aria-hidden="true">
<symbol id="m-tick" viewBox="0 0 16 16"><path d="M3.5 8.5l3 3 6-7"/></symbol>
<symbol id="m-cross" viewBox="0 0 16 16"><path d="M4 4l8 8M12 4l-8 8"/></symbol>
<symbol id="m-box" viewBox="0 0 16 16"><rect x="2.5" y="2.5" width="11" height="11"/>
<path d="M5.5 5.5l5 5M10.5 5.5l-5 5"/></symbol>
<symbol id="m-ring" viewBox="0 0 16 16"><circle cx="8" cy="8" r="5"/></symbol>
<symbol id="m-slash" viewBox="0 0 16 16"><circle cx="8" cy="8" r="5"/>
<path d="M4.5 11.5l7-7"/></symbol>
<symbol id="m-diamond" viewBox="0 0 16 16"><path d="M8 2.8L13.2 8 8 13.2 2.8 8z"/></symbol>
<symbol id="m-dash" viewBox="0 0 16 16"><path d="M4 8h8"/></symbol>
<symbol id="m-dot" viewBox="0 0 16 16"><circle cx="8" cy="8" r="1.6"/></symbol>
<symbol id="m-form" viewBox="0 0 16 16"><rect x="2.5" y="1.8" width="11" height="12.4" rx="1"/>
<path d="M5 5.5h6M5 8.5h6M5 11.5h3.5"/></symbol>
</svg>"""

_FILTERS = "\n".join(
    f'.record:has(#show-{outcome}:not(:checked)) [data-outcome="{outcome}"]{{display:none}}'
    for outcome in _OUTCOMES
)

_STYLE = """
:root{
 --paper:#fcfdfe;--field:#f2f5f9;--form:#1c4c8c;--form-2:#4e6b95;--rule:#d3dce8;
 --ink:#10141a;--ink-2:#47505b;--ink-3:#5f6873;
 --ncr:#b0261d;--ncr-wash:#fcebe8;--ok:#17663f;--ok-wash:#e5f2ea;
 --warn:#8a5400;--warn-wash:#fbf0dc;--info:#1c4c8c;--info-wash:#e8eef8;
 --muted:#5f6873;--muted-wash:#eef1f4;--focus:#1c4c8c;
 --mono:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,"Liberation Mono",monospace;
 --sans:system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",sans-serif;
 --ease:cubic-bezier(.2,0,0,1);
 color-scheme:light;interpolate-size:allow-keywords;
}
/* Print is always the light record on white paper; the dark palette is for screens only. */
@media print{:root{--paper:#fff}}
@media screen and (prefers-color-scheme:dark){:root{
 --paper:#0c121c;--field:#111a27;--form:#93b6e8;--form-2:#86a1c7;--rule:#223046;
 --ink:#e8edf4;--ink-2:#aab4c2;--ink-3:#8f9aa9;
 --ncr:#ff8f85;--ncr-wash:#3a1715;--ok:#6fd39f;--ok-wash:#10291c;
 --warn:#f1bb5c;--warn-wash:#2f230f;--info:#93b6e8;--info-wash:#16233a;
 --muted:#9aa4b2;--muted-wash:#18212e;--focus:#93b6e8;color-scheme:dark;
}}
*{box-sizing:border-box}
html{-webkit-font-smoothing:antialiased;-moz-osx-font-smoothing:grayscale;
 scroll-padding-top:4.5rem;text-size-adjust:100%}
@media (prefers-reduced-motion:no-preference){html{scroll-behavior:smooth}}
body{margin:0;background:var(--paper);color:var(--ink);font:15px/1.55 var(--sans);
 font-variant-numeric:tabular-nums}
::selection{background:var(--form);color:var(--paper)}
a{color:inherit;text-underline-offset:.2em;text-decoration-thickness:1px}
:focus-visible{outline:2px solid var(--focus);outline-offset:2px;border-radius:2px}
h1,h2,h3{margin:0;line-height:1.2;text-wrap:balance}
p{margin:0;text-wrap:pretty}
code,.mono{font-family:var(--mono);font-size:.875em}
.sheet{max-width:74rem;margin:0 auto;padding:0 clamp(1rem,4vw,3rem) 4rem}
.mark{width:1rem;height:1rem;flex:none;fill:none;stroke:currentColor;stroke-width:1.6;
 stroke-linecap:round;stroke-linejoin:round}
.mark.dot{fill:currentColor}
.ncr{--tone:var(--ncr);--wash:var(--ncr-wash)}.ok{--tone:var(--ok);--wash:var(--ok-wash)}
.warn{--tone:var(--warn);--wash:var(--warn-wash)}.info{--tone:var(--info);--wash:var(--info-wash)}
.muted{--tone:var(--muted);--wash:var(--muted-wash)}
.label{font-size:.6875rem;line-height:1.3;font-weight:600;letter-spacing:.06em;
 text-transform:uppercase;color:var(--form-2)}

/* Running head: where the reader is and where each part of the record lives. */
.runhead{position:sticky;top:0;z-index:2;background:var(--paper);
 border-bottom:1px solid var(--rule);padding-top:env(safe-area-inset-top,0px)}
.runhead .in{max-width:74rem;margin:0 auto;padding:.5rem clamp(1rem,4vw,3rem);display:flex;
 align-items:center;gap:1.25rem;min-height:3rem}
.brand{display:flex;align-items:center;gap:.5rem;font-weight:650;letter-spacing:-.01em;
 color:var(--form);flex:none}
.brand .mark{width:1.1rem;height:1.1rem}
.brand span{color:var(--ink-3);font-weight:500}
.runhead nav{display:flex;gap:.25rem;overflow-x:auto;margin-left:auto;scrollbar-width:none}
.runhead nav a{display:inline-flex;align-items:center;gap:.4rem;padding:.35rem .6rem;
 min-height:2.25rem;border-radius:3px;text-decoration:none;color:var(--ink-2);
 font-size:.8125rem;white-space:nowrap;transition:background-color .15s var(--ease),
 color .15s var(--ease)}
.runhead nav a:hover{background:var(--field);color:var(--ink)}
.runhead nav b{font-weight:600;color:var(--ink)}

/* Title block. */
.title{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:1.5rem 2.5rem;
 align-items:end;padding:2.25rem 0 1.25rem;border-bottom:2px solid var(--form)}
.title h1{font-size:clamp(1.6rem,1.2rem + 1.4vw,2.25rem);font-weight:650;
 letter-spacing:-.022em;overflow-wrap:anywhere}
.title p{margin-top:.5rem;color:var(--ink-2);max-width:62ch}
.stamp{color:var(--tone);border:2px solid currentColor;border-radius:3px;
 padding:.7rem 1.1rem .75rem;min-width:13.5rem;display:grid;gap:.1rem;justify-items:center;
 box-shadow:inset 0 0 0 3px var(--paper),inset 0 0 0 4px currentColor;text-align:center}
.stamp strong{display:flex;align-items:center;gap:.45rem;font-size:1.05rem;
 letter-spacing:.12em;text-transform:uppercase}
.stamp strong .mark{width:1.15rem;height:1.15rem;stroke-width:2}
.stamp span{font-size:.8125rem}

/* Ruled field strip, drawn with a 1px gap over the rule colour. */
.fields{display:flex;flex-wrap:wrap;gap:1px;background:var(--rule);
 border:1px solid var(--rule);border-top:0;margin:0}
.fields div{flex:1 1 auto;background:var(--paper);padding:.5rem .9rem .6rem;min-width:0}
.fields .wide{flex-grow:2}
.fields dt{margin-bottom:.15rem}
.fields dd{margin:0;overflow-wrap:break-word;font-size:.875rem}

/* Tally. */
.tally{display:flex;flex-wrap:wrap;align-items:center;gap:.75rem 1.5rem;padding:1rem 0 .9rem}
.tally .item{display:inline-flex;align-items:center;gap:.4rem;color:var(--tone)}
.tally .item b,.tally .total b{font-size:1.25rem;font-weight:650;color:var(--ink)}
.tally .item span,.tally .total{color:var(--ink-2);font-size:.875rem}
.strip{display:flex;gap:2px;height:6px;flex:1 0 100%}
.strip i{background:var(--tone);border-radius:1px;min-width:3px}

/* Sections. */
section{margin-top:2.75rem}
.head{display:flex;align-items:baseline;flex-wrap:wrap;gap:.35rem .75rem;padding-bottom:.6rem;
 border-bottom:1px solid var(--form)}
.head h2{font-size:1.25rem;font-weight:650;letter-spacing:-.015em}
.head .note{color:var(--ink-3);font-size:.8125rem}
.empty{padding:1rem 0;color:var(--ink-2)}

/* Balloons: characteristic numbers, one left axis for every row. */
.bal{display:inline-grid;place-items:center;width:1.75rem;height:1.75rem;border-radius:50%;
 border:1.5px solid var(--form);color:var(--form);font-size:.8125rem;font-weight:650;
 text-decoration:none;flex:none;justify-self:start;transition:background-color .15s var(--ease),
 color .15s var(--ease)}
.bal.wide{width:auto;min-width:1.75rem;padding:0 .4rem;border-radius:999px}
a.bal:hover{background:var(--form);color:var(--paper)}
.bal.hit{border-color:var(--ncr);color:var(--ncr)}
a.bal.hit:hover{background:var(--ncr);color:var(--paper)}

/* Nonconformance reports. */
.ncr-report{display:grid;grid-template-columns:2.75rem minmax(0,1fr);padding:1.25rem 0;
 border-bottom:1px solid var(--rule)}
.ncr-report .body{display:grid;gap:.9rem;min-width:0}
.ncr-report h3{font-family:var(--mono);font-size:.9375rem;font-weight:650;
 overflow-wrap:anywhere}
.ncr-report .what{color:var(--ink-2);margin-top:.2rem}
.facts{display:flex;flex-wrap:wrap;gap:.35rem 1.5rem;margin:0}
.facts div{display:flex;gap:.45rem;align-items:baseline;min-width:0}
.facts dd{margin:0;overflow-wrap:anywhere;font-size:.875rem}
.sev{display:inline-flex;align-items:center;gap:.45rem;color:var(--ink);font-weight:600}
.bars{display:inline-flex;align-items:flex-end;gap:2px;height:.75rem}
.bars i{width:3px;background:var(--rule);border-radius:1px}
.bars i:nth-child(1){height:40%}.bars i:nth-child(2){height:60%}
.bars i:nth-child(3){height:80%}.bars i:nth-child(4){height:100%}
.bars i.on{background:var(--tone)}
.action{padding:.6rem .85rem;background:var(--field);border-left:1px solid var(--form)}
.action p{margin-top:.15rem}

/* Requirement against result. */
.compare{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(18rem,100%),1fr));
 gap:1px;background:var(--rule);border:1px solid var(--rule)}
.compare>div{background:var(--paper);min-width:0}
.compare .label{display:flex;justify-content:space-between;gap:1rem;padding:.45rem .75rem;
 border-bottom:1px solid var(--rule)}
.compare .label span{text-transform:none;letter-spacing:0;font-weight:500;color:var(--ink-3)}
.lines{margin:0;padding:.55rem 0;font:.8125rem/1.6 var(--mono);max-height:24rem;
 overflow:auto}
.lines span{display:block;padding:0 .75rem;white-space:pre-wrap;overflow-wrap:anywhere;
 min-height:1.6em}
.lines .del{background:var(--muted-wash);color:var(--ink-2)}
.lines .add{background:var(--ncr-wash);color:var(--ink);box-shadow:inset 2px 0 var(--ncr)}
.lines mark{background:none;color:var(--ncr);font-weight:600;text-decoration:underline;
 text-decoration-thickness:1px;text-underline-offset:.22em}
.lines .del mark{color:var(--ink);font-weight:600;text-decoration-style:dotted}

/* Characteristic accountability. */
.tools{display:flex;flex-wrap:wrap;align-items:center;gap:.25rem 1rem;padding:.6rem 0;
 border-bottom:1px solid var(--rule)}
.tools fieldset{display:contents}
.tools legend{float:left;margin-right:.25rem}
.filter{display:inline-flex;align-items:center;gap:.45rem;cursor:pointer;font-size:.8125rem;
 color:var(--ink-2);min-height:2.5rem;user-select:none}
.filter input{appearance:none;margin:0;width:1rem;height:1rem;border:1.5px solid var(--form);
 border-radius:2px;display:grid;place-items:center;cursor:pointer;
 transition:background-color .12s var(--ease)}
.filter input::after{content:"";width:.5rem;height:.28rem;border:solid var(--paper);
 border-width:0 0 2px 2px;rotate:-45deg;translate:0 -1px;opacity:0;
 transition:opacity .12s var(--ease)}
.filter input:checked{background:var(--form)}
.filter input:checked::after{opacity:1}
.filter b{color:var(--ink);font-weight:600}
.filter .mark{color:var(--tone)}
.cols,.row>summary{display:grid;
 grid-template-columns:2.75rem minmax(0,1fr) 5.5rem 9.5rem 1rem;gap:.75rem;align-items:center}
.cols{padding:.55rem 0 .45rem;border-bottom:1.5px solid var(--form)}
.row{border-bottom:1px solid var(--rule);content-visibility:auto;
 contain-intrinsic-size:auto 3.5rem}
.row>summary{list-style:none;cursor:pointer;padding:.65rem 0;min-height:3.25rem;
 transition:background-color .15s var(--ease)}
.row>summary::-webkit-details-marker,.raw>summary::-webkit-details-marker{display:none}
.row>summary:hover{background:var(--field)}
.row .id{font-family:var(--mono);font-size:.84rem;font-weight:600;overflow-wrap:anywhere}
.row .msg{display:block;color:var(--ink-2);font-size:.875rem;margin-top:.05rem}
.req{font-size:.8125rem;color:var(--ink-2)}.req.yes{color:var(--ink);font-weight:600}
.out{display:inline-flex;align-items:center;gap:.4rem;color:var(--tone);font-weight:600;
 font-size:.875rem}
.out span{color:var(--ink)}
.chev{width:1rem;height:1rem;color:var(--ink-3);fill:none;stroke:currentColor;
 stroke-width:1.6;stroke-linecap:round;stroke-linejoin:round;transition:rotate .2s var(--ease)}
details[open]>summary .chev{rotate:90deg}
.row .detail{padding:.25rem 0 1.25rem calc(2.75rem + .75rem);display:grid;gap:.75rem}
.raw>summary{display:inline-flex;align-items:center;gap:.4rem;cursor:pointer;list-style:none;
 font-size:.8125rem;color:var(--form);font-weight:600;min-height:2.25rem}
.raw>summary .chev{color:var(--form)}
.flag{color:var(--form);font-weight:500;white-space:nowrap}
.back{font-size:.875rem;color:var(--form);font-weight:600;text-decoration:underline;
 text-decoration-color:color-mix(in srgb,currentColor 40%,transparent)}
.ncr-report:target{animation:found 1.8s var(--ease)}
pre.json{margin:.35rem 0 0;padding:.75rem .9rem;background:var(--field);
 font:.8125rem/1.55 var(--mono);white-space:pre-wrap;overflow-wrap:anywhere;
 max-height:30rem;overflow:auto}
.row:target>summary{animation:found 1.8s var(--ease)}
@keyframes found{from{background:var(--info-wash)}to{background:transparent}}

/* Conditions and coverage. */
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(20rem,100%),1fr));
 gap:1.75rem 2.5rem;margin-top:1.25rem}
.grid2 h3{font-size:.9375rem;font-weight:650;margin-bottom:.35rem}
.kv{display:grid;grid-template-columns:minmax(8rem,max-content) minmax(0,1fr);margin:0;
 font-size:.875rem}
.kv dt,.kv dd{padding:.4rem 0;border-bottom:1px solid var(--rule)}
.kv dt{color:var(--ink-2);padding-right:1.5rem}
.kv dd{margin:0;overflow-wrap:anywhere}
.yes{color:var(--ink);font-weight:600}.no,.none{color:var(--ink-3)}
table{width:100%;border-collapse:collapse;font-size:.875rem}
th{text-align:left;padding:.5rem .75rem .45rem 0;border-bottom:1.5px solid var(--form)}
td{padding:.5rem .75rem .5rem 0;border-bottom:1px solid var(--rule);vertical-align:top;
 overflow-wrap:anywhere}
.scroll{overflow-x:auto}

/* Record integrity and close. */
.integrity{display:flex;align-items:center;gap:.6rem;margin-top:1.25rem;font-size:.875rem;
 color:var(--ink-2)}
.integrity .mark{color:var(--tone)}
footer{margin-top:3.5rem;padding-top:1rem;border-top:2px solid var(--form);display:flex;
 flex-wrap:wrap;justify-content:space-between;gap:.5rem 2rem;color:var(--ink-3);
 font-size:.8125rem}

details::details-content{transition:height .22s var(--ease),
 content-visibility .22s var(--ease) allow-discrete;height:0;overflow:clip}
details[open]::details-content{height:auto}
@media (prefers-reduced-motion:reduce){*,*::before,*::after,::details-content{
 transition:none!important;animation:none!important}}

@media (max-width:48rem){
 html{scroll-padding-top:7.5rem}
 .title{grid-template-columns:1fr;align-items:start}
 .stamp{justify-self:start;min-width:0}
 .brand span{display:none}
 .runhead .in{flex-wrap:wrap;gap:.25rem .75rem;padding-block:.4rem}
 .runhead nav{margin-left:-.6rem;width:calc(100% + .6rem);flex-wrap:wrap;overflow:visible}
 .runhead nav a{min-height:2.75rem}
 .cols{display:none}
 .row>summary{grid-template-columns:2.25rem minmax(0,1fr) auto;row-gap:.3rem}
 .row>summary .what{grid-column:2;grid-row:1}
 .row>summary .out{grid-column:3;grid-row:1;justify-self:end;align-self:start}
 .row>summary .req{grid-column:2;grid-row:2;color:var(--ink-3);font-weight:400}
 .row>summary .chev{display:none}
 .row .detail{padding-left:0}
 .ncr-report{grid-template-columns:2.25rem minmax(0,1fr)}
}
@media print{
 .head{break-after:avoid}
 .row>summary,.compare,.ncr-report .body>div:first-child{break-inside:avoid}
 body{font-size:10.5pt}
 .runhead,.tools{display:none}
 .row{content-visibility:visible}
 [data-outcome]{display:block!important}
 details::details-content{height:auto!important;content-visibility:visible!important}
 .lines,pre.json{max-height:none;overflow:visible}
 .chev{display:none}
}
"""

_TEMPLATE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="light dark">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline';
 base-uri 'none'; form-action 'none'">
<title>{{ stamp.word }} · {{ target_identity }} · Falter</title>
<style>{{ style }}
{{ filters }}</style></head><body class="record">{{ marks }}
{%- macro mark(name) -%}
<svg class="mark {{ name }}" aria-hidden="true"><use href="#m-{{ name }}"/></svg>
{%- endmacro -%}
{%- macro outcome(value) -%}{%- set o = outcomes[value] -%}
<span class="out {{ o[1] }}">{{ mark(o[2]) }}<span>{{ o[0] }}</span></span>
{%- endmacro -%}
{%- macro value(v) -%}
{%- if v is sameas true %}<span class="yes">Yes</span>
{%- elif v is sameas false %}<span class="no">No</span>
{%- elif v is none or v == "" %}<span class="none">Not recorded</span>
{%- else %}<span class="mono">{{ v }}</span>{% endif -%}
{%- endmacro -%}
{%- macro kv(rows) -%}
<dl class="kv">{% for key, v in rows %}<dt>{{ key }}</dt><dd>{{ value(v) }}</dd>{% endfor %}</dl>
{%- endmacro -%}
{%- macro segments(text, segs) -%}
{%- if segs is none %}{{ text }}{% else %}{% for part, marked in segs if part -%}
{%- if marked %}<mark>{{ part }}</mark>{% else %}{{ part }}{% endif %}{% endfor %}{% endif -%}
{%- endmacro -%}
{%- macro compare(c) -%}
<div class="compare">
<div><div class="label">Requirement<span>expected</span></div><pre class="lines">
{%- for text, segs in c.expected %}<span{% if segs is not none %} class="del"{% endif %}>
{{- segments(text, segs) }}</span>{% endfor %}</pre></div>
<div><div class="label">Result<span>observed
{%- if c.changed %} · {{ c.changed }} differing line{{ "" if c.changed == 1 else "s" }}
{%- endif %}</span></div><pre class="lines">
{%- for text, segs in c.observed %}<span{% if segs is not none %} class="add"{% endif %}>
{{- segments(text, segs) }}</span>{% endfor %}</pre></div>
</div>
{%- endmacro -%}
{%- macro chev() -%}
<svg class="chev" viewBox="0 0 16 16" aria-hidden="true"><path d="M6 4l4 4-4 4"/></svg>
{%- endmacro -%}

<header class="runhead"><div class="in">
<span class="brand">{{ mark("form") }}Falter <span>Evidence record</span></span>
<nav aria-label="Record contents">
{%- if findings is not none %}<a class="jump" href="#findings">
<span>Findings</span><b>{{ findings|length }}</b></a>{% endif %}
<a class="jump" href="#checks"><span>Checks</span><b>{{ checks|length }}</b></a>
{%- if coverage %}<a class="jump" href="#coverage"><span>Coverage</span>
<b>{{ coverage.probed }}/{{ coverage.total }}</b></a>{% endif %}
{%- if unconfirmed %}<a class="jump" href="#unconfirmed"><span>Unconfirmed</span>
<b>{{ unconfirmed|length }}</b></a>{% endif %}
<a class="jump" href="#conditions">Conditions</a>
<a class="jump" href="#raw">Raw record</a>
</nav></div></header>

<main class="sheet">
<div class="title">
<div><h1>{{ target_identity }}</h1><p>{{ summary }}</p></div>
<div class="stamp {{ stamp.tone }}" role="status">
<strong>{{ mark(stamp.mark) }}{{ stamp.word }}</strong>
<span>{{ stamp.gate }} · CI exit <b>{{ exit_code }}</b></span></div>
</div>
<dl class="fields">
<div class="wide"><dt class="label">Run</dt><dd class="mono">{{ run_id }}</dd></div>
<div><dt class="label">Scope</dt><dd class="mono">{{ scope }}</dd></div>
{%- for label, v in fields %}
<div><dt class="label">{{ label }}</dt><dd class="mono">{{ v }}</dd></div>
{%- endfor %}
</dl>
<div class="tally" aria-label="Outcome tally">
<span class="total"><b>{{ checks|length }}</b>
check{{ "" if checks|length == 1 else "s" }}</span>
{%- for value, n in tally %}{% set o = outcomes[value] %}
<span class="item {{ o[1] }}">{{ mark(o[2]) }}<b>{{ n }}</b><span>{{ o[0]|lower }}</span></span>
{%- endfor %}
{%- if checks %}<span class="strip" aria-hidden="true">{% for value, n in tally %}
<i class="{{ outcomes[value][1] }}" style="flex:{{ n }}"></i>{% endfor %}</span>{% endif %}
</div>

<section id="findings" aria-labelledby="findings-h">
<div class="head"><h2 id="findings-h">Findings</h2>
<span class="note">Each filed as a nonconformance report against its numbered check.</span></div>
{%- if findings is none %}<pre class="json">{{ findings_raw }}</pre>
{%- elif not findings %}<p class="empty">No findings were recorded.</p>
{%- else %}{% for f in findings %}
<article class="ncr-report"{% if f.number %} id="ncr-{{ f.number }}"{% endif %}>
<div>{% if f.number %}<a class="bal hit" href="#c-{{ f.number }}"
 aria-label="Check {{ f.number }}">{{ f.number }}</a>
{%- else %}<span class="bal hit">–</span>{% endif %}</div>
<div class="body">
<div><h3>{{ f.check_id }}</h3>
{%- if f.message %}<p class="what">{{ f.message }}</p>{% endif %}</div>
<dl class="facts">
{%- if f.severity %}<div><dt class="label">Severity</dt><dd>
<span class="sev {{ f.tone }}"><span class="bars" aria-hidden="true">
{%- for n in range(4) %}<i{% if n < f.level %} class="on"{% endif %}></i>{% endfor -%}
</span>{{ f.severity }}</span></dd></div>{% endif %}
{%- for label, v in f.facts %}<div><dt class="label">{{ label }}</dt>
<dd class="mono">{{ v }}</dd></div>{% endfor %}
</dl>
{%- if f.compare %}{{ compare(f.compare) }}{% endif %}
{%- if f.remediation %}<div class="action"><span class="label">Corrective action</span>
<p>{{ f.remediation }}</p></div>{% endif %}
{%- if f.meta %}<dl class="facts">{% for label, v in f.meta %}
<div><dt class="label">{{ label }}</dt><dd class="mono">{{ v }}</dd></div>
{%- endfor %}</dl>{% endif %}
</div>
</article>{% endfor %}{% endif %}
</section>

<section id="checks" aria-labelledby="checks-h">
<div class="head"><h2 id="checks-h">Checks</h2>
<span class="note">Problems first. Open a row for its recorded evidence.</span></div>
{%- if checks %}
<div class="tools"><fieldset><legend class="label">Show</legend>
{%- for value, n in tally %}{% set o = outcomes[value] %}
<label class="filter {{ o[1] }}"><input type="checkbox" id="show-{{ value }}" checked>
{{ mark(o[2]) }}{{ o[0] }} <b>{{ n }}</b></label>{% endfor %}
</fieldset></div>
<div class="cols" aria-hidden="true"><span class="label">No.</span>
<span class="label">Check</span><span class="label">Level</span>
<span class="label">Result</span><span></span></div>
{%- for c in checks %}
<details class="row" id="c-{{ c.number }}" data-outcome="{{ c.outcome }}"
{%- if c.open %} open{% endif %}>
<summary><span class="bal wide{% if c.tone == 'ncr' %} hit{% endif %}">{{ c.number }}</span>
<span class="what"><span class="id">{{ c.check_id }}</span>
<span class="msg">{{ c.message }}
{%- if c.reported %} · <a class="flag" href="#ncr-{{ c.number }}">filed as a finding</a>
{%- endif %}</span></span>
<span class="req{% if c.required %} yes{% endif %}">
{{- "Required" if c.required else "Optional" }}</span>
{{ outcome(c.outcome) }}{{ chev() }}</summary>
<div class="detail">
{%- if c.reported %}<a class="back" href="#ncr-{{ c.number }}">Filed above as a finding,
with requirement against result</a>
{%- elif c.compare %}{{ compare(c.compare) }}{% endif %}
<details class="raw"{% if not c.compare %} open{% endif %}>
<summary>{{ chev() }}Recorded evidence</summary><pre class="json">{{ c.evidence }}</pre></details>
</div></details>{% endfor %}
{%- else %}<p class="empty">This run recorded no checks.</p>{% endif %}
</section>

{%- if coverage %}
<section id="coverage" aria-labelledby="coverage-h">
<div class="head"><h2 id="coverage-h">Tool coverage</h2>
<span class="note">{{ coverage.probed }} of {{ coverage.total }} tools probed,
{{ coverage.succeeded }} accepted a valid call. Read findings against this.</span></div>
{%- if coverage.rows %}<div class="scroll"><table>
<thead><tr><th class="label">Tool</th><th class="label">Probed</th>
<th class="label">Valid call accepted</th><th class="label">Note</th></tr></thead><tbody>
{%- for name, probed, succeeded, note in coverage.rows %}<tr><td class="mono">{{ name }}</td>
<td>{{ value(probed) }}</td><td>{{ value(succeeded) }}</td>
<td>{% if note %}{{ note }}{% else %}<span class="none">None</span>{% endif %}</td></tr>
{%- endfor %}</tbody></table></div>{% endif %}
</section>{% endif %}

{%- if unconfirmed %}
<section id="unconfirmed" aria-labelledby="unconfirmed-h">
<div class="head"><h2 id="unconfirmed-h">Unconfirmed observations</h2>
<span class="note">Seen once and not reproduced by confirmation reruns, so not findings.</span>
</div>
{%- for item in unconfirmed %}
<details class="row"><summary><span class="bal wide">–</span>
<span class="what"><span class="id">{{ item.check_id }}</span>
<span class="msg">{{ item.message }}</span></span>
<span class="req">Unconfirmed</span>
{%- if item.outcome %}{{ outcome(item.outcome) }}{% else %}<span></span>{% endif %}
{{- chev() }}</summary>
<div class="detail"><pre class="json">{{ item.raw }}</pre></div></details>{% endfor %}
</section>{% endif %}

<section id="conditions" aria-labelledby="conditions-h">
<div class="head"><h2 id="conditions-h">Inspection conditions</h2>
<span class="note">How and where the run was executed.</span></div>
<div class="grid2">
{%- for title, rows, raw in conditions %}<div><h3>{{ title }}</h3>
{%- if rows is not none %}{{ kv(rows) }}{% else %}<pre class="json">{{ raw }}</pre>{% endif %}
</div>{% endfor %}
</div>
<p class="integrity {{ integrity.tone }}">{{ mark(integrity.mark) }}{{ integrity.text }}</p>
</section>

<section id="raw" aria-labelledby="raw-h">
<div class="head"><h2 id="raw-h">Raw record</h2>
<span class="note">{{ evidence_count }} run evidence
entr{{ "y" if evidence_count == 1 else "ies" }}, as stored in result.json.</span></div>
<details class="raw"><summary>{{ chev() }}Run evidence</summary>
<pre class="json">{{ evidence }}</pre></details>
</section>

<footer>
<span>Falter{% if version %} {{ version }}{% endif %} · rendered offline from result.json</span>
<span>Values are shown as recorded and escaped. Nothing on this page runs code.</span>
</footer>
</main></body></html>"""


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, indent=2)


def _scalar(value: Any) -> bool:
    return value is None or isinstance(value, (str, int, float, bool))


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _label(key: str) -> str:
    words = [
        word.upper() if word in {"cpu", "id", "ci", "dns", "tls", "rpc", "url", "mrtr"} else word
        for word in key.replace("_", " ").split()
    ]
    text = " ".join(words)
    return text[:1].upper() + text[1:]


def _rows(value: Any) -> list[tuple[str, Any]] | None:
    """Key-value rows for a flat dictionary; None when it needs the raw JSON view."""
    if not isinstance(value, dict) or not all(_scalar(item) for item in value.values()):
        return None
    return [(_label(str(key)), item) for key, item in value.items()]


def _when(value: Any) -> str | None:
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if moment.utcoffset() is None:
        return moment.strftime("%Y-%m-%d %H:%M:%S")
    return moment.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def _duration(data: dict[str, Any]) -> str | None:
    try:
        started = datetime.fromisoformat(data["started_at"])
        seconds = (datetime.fromisoformat(data["finished_at"]) - started).total_seconds()
    except (KeyError, TypeError, ValueError):
        return None
    if seconds < 0:
        return None
    return f"{seconds:.1f} s" if seconds < 120 else f"{seconds / 60:.1f} min"


def _compare(evidence: dict[str, Any], work: list[int]) -> dict[str, Any] | None:
    """Requirement and result as aligned lines, marking only the lines that differ."""
    if "expected" not in evidence and "observed" not in evidence:
        return None
    expected = _json(evidence.get("expected")).splitlines()[:_DIFF_LINES]
    observed = _json(evidence.get("observed")).splitlines()[:_DIFF_LINES]
    left: list[list[tuple[str, bool]] | None] = [None] * len(expected)
    right: list[list[tuple[str, bool]] | None] = [None] * len(observed)
    matcher = difflib.SequenceMatcher(a=expected, b=observed, autojunk=False)
    for tag, a1, a2, b1, b2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        for offset in range(max(a2 - a1, b2 - b1)):
            a = a1 + offset if a1 + offset < a2 else None
            b = b1 + offset if b1 + offset < b2 else None
            old, new = _segments(
                expected[a] if a is not None else None,
                observed[b] if b is not None else None,
                work,
            )
            if a is not None:
                left[a] = old
            if b is not None:
                right[b] = new
    return {
        "expected": [(line, segs) for line, segs in zip(expected, left, strict=True)],
        "observed": [(line, segs) for line, segs in zip(observed, right, strict=True)],
        "changed": sum(segs is not None for segs in right),
    }


_STRUCTURE = '",:[]{} '


def _whole(head: str, middle: str, tail: str) -> list[tuple[str, bool]]:
    """Mark a differing value as one span, leaving JSON punctuation around it unmarked."""
    core = middle.rstrip(_STRUCTURE)
    lead = len(core) - len(core.lstrip(_STRUCTURE))
    return [
        (head + core[:lead], False),
        (core[lead:], True),
        (middle[len(core) :] + tail, False),
    ]


def _segments(
    old: str | None, new: str | None, work: list[int]
) -> tuple[list[tuple[str, bool]], list[tuple[str, bool]]]:
    """Mark the characters that differ between a changed pair of lines.

    A line with no counterpart is marked by its row wash alone. A pair whose differing middle
    is too unlike to align is marked as one span, so the reader is not handed confetti.
    """
    if old is None or new is None:
        return [(old or "", False)], [(new or "", False)]
    # Judge similarity on the differing middle only: a shared key or indent would otherwise
    # make two unrelated values look alike and scatter marks through them.
    start = len(os.path.commonprefix([old, new]))
    end = len(os.path.commonprefix([old[start:][::-1], new[start:][::-1]]))
    # Widen to whole tokens, so 10 against 12 marks the number rather than one digit.
    while start and old[start - 1].isalnum() and old[max(start - 2, 0) : start - 1] != "\\":
        start -= 1
    while end and old[len(old) - end].isalnum() and new[len(new) - end].isalnum():
        end -= 1
    old_mid, new_mid = old[start : len(old) - end], new[start : len(new) - end]
    head, tail = old[:start], old[len(old) - end :]
    cost = len(old_mid) * len(new_mid)
    if cost > _PAIR_WORK or cost > work[0]:
        return _whole(head, old_mid, tail), _whole(head, new_mid, tail)
    work[0] -= cost
    matcher = difflib.SequenceMatcher(a=old_mid, b=new_mid, autojunk=False)
    if matcher.ratio() < 0.6:
        return _whole(head, old_mid, tail), _whole(head, new_mid, tail)
    left: list[tuple[str, bool]] = [(head, False)]
    right: list[tuple[str, bool]] = [(head, False)]
    for tag, a1, a2, b1, b2 in matcher.get_opcodes():
        if a2 > a1:
            left.append((old_mid[a1:a2], tag != "equal"))
        if b2 > b1:
            right.append((new_mid[b1:b2], tag != "equal"))
    return [*left, (tail, False)], [*right, (tail, False)]


def _excerpt(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _findings(
    value: Any, checks: list[dict[str, Any]], work: list[int]
) -> list[dict[str, Any]] | None:
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        return None
    by_number = {check["number"]: check for check in checks}
    by_id = {check["check_id"]: check["number"] for check in reversed(checks)}
    rendered = []
    for item in value:
        check_id = _text(item.get("check_id")) or "finding"
        reference = _CHECK_REFERENCE.fullmatch(str(item.get("evidence_reference", "")))
        number = int(reference.group(1)) + 1 if reference else by_id.get(check_id)
        check = by_number.get(number) if number is not None else None
        if check is None:
            number = None
        severity = _text(item.get("severity"))
        tone = _SEVERITY.get((severity or "").lower(), "muted")
        facts = [
            (label, item[key])
            for label, key in (
                ("Tool", "tool"),
                ("Scenario", "scenario"),
                ("Confidence", "confidence"),
                ("Rule", "rule_basis"),
            )
            if _scalar(item.get(key)) and item.get(key) not in (None, "")
        ]
        meta = [
            (label, item[key] if _scalar(item[key]) else _json(item[key]))
            for label, key in (
                ("Source", "rule_source"),
                ("Evidence", "evidence_reference"),
                ("Reproduce", "reproduction"),
            )
            if item.get(key) not in (None, "")
        ]
        fingerprint = _text(item.get("fingerprint"))
        if fingerprint:
            meta.append(("Fingerprint", fingerprint[:16]))
        rendered.append(
            {
                "check_id": check_id,
                "number": number,
                "message": _excerpt(check["message"], _FINDING_MESSAGE_CHARS) if check else None,
                "severity": severity,
                "tone": tone,
                "level": _SEVERITY_LEVEL.get((severity or "").lower(), 0),
                "facts": facts,
                "compare": _compare(item, work),
                "remediation": _text(item.get("remediation")),
                "meta": meta,
            }
        )
    return rendered


def _coverage(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    counts = [value.get(key) for key in ("tools_total", "tools_probed", "tools_succeeded")]
    if not all(type(count) is int for count in counts):
        return None
    rows = []
    tools = value.get("tools")
    if isinstance(tools, dict):
        for name, tool in sorted(tools.items()):
            if isinstance(tool, dict):
                probed, succeeded = tool.get("probed"), tool.get("succeeded")
                rows.append(
                    (
                        str(name),
                        probed if isinstance(probed, bool) else None,
                        succeeded if isinstance(succeeded, bool) else None,
                        _text(tool.get("note")),
                    )
                )
    total, probed_count, succeeded_count = counts
    return {
        "total": total,
        "probed": probed_count,
        "succeeded": succeeded_count,
        "rows": rows,
    }


def _unconfirmed(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    outcomes = {outcome.value for outcome in Outcome}
    return [
        {
            "check_id": _text(item.get("check_id")) or "observation",
            "message": _text(item.get("message")) or "",
            "outcome": item.get("outcome") if item.get("outcome") in outcomes else None,
            "raw": _json(item),
        }
        for item in value
        if isinstance(item, dict)
    ]


_USAGE_ALIASES = {"captured_bytes": "capture_bytes"}


def _limits(budgets: Any, usage: Any) -> tuple[str, list[tuple[str, Any]] | None, str]:
    """Budgets with the amount used beside each, so the reader sees headroom at a glance."""
    raw = _json({"budgets": budgets, "usage": usage})
    budgets = budgets if isinstance(budgets, dict) else {}
    usage = usage if isinstance(usage, dict) else {}
    if not all(_scalar(item) for item in (*budgets.values(), *usage.values())):
        return ("Budgets and usage", None, raw)
    used = {_USAGE_ALIASES.get(key, key): value for key, value in usage.items()}
    rows: list[tuple[str, Any]] = []
    for key, limit in budgets.items():
        value = used.pop(key, None)
        rows.append((_label(key), f"{value} of {limit}" if value is not None else limit))
    rows.extend((_label(key) + " used", value) for key, value in used.items())
    return ("Budgets and usage", rows, raw)


def _summary(data: dict[str, Any], checks: list[dict[str, Any]]) -> str:
    scope = data["scope"].replace("_", " ").capitalize()
    transport = _text(data.get("transport"))
    if transport:
        scope += f" over {transport}"
    required = [item for item in checks if item["required"]]
    open_required = sum(item["outcome"] != Outcome.PASS for item in required)
    if not required:
        return f"{scope}. No required checks were recorded."
    if open_required:
        return f"{scope}. {open_required} of {len(required)} required checks did not pass."
    return f"{scope}. All {len(required)} required checks passed."


def render_report(run_directory: Path, output: Path) -> None:
    """Read a bounded result and create an owner-only HTML report, without executing it."""
    try:
        (run_directory / "manifest.json").lstat()
    except FileNotFoundError:
        data = read_json(run_directory / "result.json")
        verified = False
    else:
        data = load_documents(run_directory)["result.json"]
        verified = True
    if not isinstance(data, dict) or data.get("schema_version") != "1":
        raise ValueError("invalid result schema")
    if any(not isinstance(data.get(key), str) for key in ("run_id", "target_identity", "scope")):
        raise ValueError("invalid result metadata")
    if type(data.get("exit_code")) is not int or data["exit_code"] not in (0, 1, 2):
        raise ValueError("invalid result exit code")
    if not isinstance(data.get("platform"), dict) or not isinstance(data.get("controls"), dict):
        raise ValueError("invalid result metadata")
    checks = data.get("checks")
    if not isinstance(checks, list):
        raise ValueError("invalid checks")
    rendered_checks = []
    work = [_REPORT_WORK]
    outcomes = {outcome.value for outcome in Outcome}
    for index, check in enumerate(checks):
        if (
            not isinstance(check, dict)
            or not isinstance(check.get("check_id"), str)
            or not isinstance(check.get("message"), str)
            or not isinstance(check.get("outcome"), str)
            or check.get("outcome") not in outcomes
            or type(check.get("required")) is not bool
            or not isinstance(check.get("evidence"), dict)
        ):
            raise ValueError("invalid check")
        rendered_checks.append(
            {
                **check,
                "number": index + 1,
                "tone": _OUTCOMES[check["outcome"]][1],
                "evidence": _json(check["evidence"]),
                # Expected against observed only reads as a defect on a failure; on a pass the
                # two can be different kinds of data (a schema and an instance).
                "compare": (
                    _compare(check["evidence"], work) if check["outcome"] == Outcome.FAIL else None
                ),
                "open": check["outcome"] in _OPEN,
            }
        )
    evidence = data.get("evidence", [])
    if not isinstance(evidence, list):
        raise ValueError("invalid run evidence")

    raw_findings = data.get("findings", [])
    findings = _findings(raw_findings, rendered_checks, work)
    reported = {finding["number"] for finding in findings or [] if finding["number"]}
    for item in rendered_checks:
        item["reported"] = item["number"] in reported
        item["open"] = item["open"] and not item["reported"]
    rendered_checks.sort(key=lambda item: (_ORDER.index(item["outcome"]), item["number"]))
    tally = [
        (outcome, n)
        for outcome in _ORDER
        if (n := sum(item["outcome"] == outcome for item in rendered_checks))
    ]
    tone, word, gate = _STAMPS[data["exit_code"]]
    fields = [
        (label, v)
        for label, v in (
            ("Transport", _text(data.get("transport"))),
            ("Protocol", _text(data.get("protocol_revision"))),
            ("Recorded", _when(data.get("started_at"))),
            ("Duration", _duration(data)),
        )
        if v
    ]
    inspected, exercised = data.get("tools_inspected"), data.get("tools_exercised")
    if isinstance(inspected, list) and isinstance(exercised, list):
        fields.append(("Tools", f"{len(inspected)} inspected · {len(exercised)} exercised"))
    conditions = [
        ("Controls", _rows(data["controls"]), _json(data["controls"])),
        ("Platform", _rows(data["platform"]), _json(data["platform"])),
    ]
    if isinstance(data.get("budgets"), dict) or isinstance(data.get("usage"), dict):
        conditions.append(_limits(data.get("budgets"), data.get("usage")))
    integrity = (
        {
            "tone": "ok",
            "mark": "tick",
            "text": "Bundle verified: every file matches its manifest.json hash.",
        }
        if verified
        else {
            "tone": "warn",
            "mark": "ring",
            "text": "No manifest.json: result.json was read without an integrity check.",
        }
    )
    html = (
        Environment(autoescape=True)
        .from_string(_TEMPLATE)
        .render(
            style=Markup(_STYLE),
            filters=Markup(_FILTERS),
            marks=Markup(_MARKS),
            run_id=data["run_id"],
            target_identity=data["target_identity"],
            scope=data["scope"],
            exit_code=data["exit_code"],
            summary=_summary(data, rendered_checks),
            stamp={
                "tone": tone,
                "word": word,
                "gate": gate,
                "mark": {"ok": "tick", "ncr": "cross"}.get(tone, "ring"),
            },
            fields=fields,
            outcomes=_OUTCOMES,
            tally=tally,
            checks=rendered_checks,
            findings=findings,
            findings_raw=_json(raw_findings),
            coverage=_coverage(data.get("coverage")),
            unconfirmed=_unconfirmed(data.get("unconfirmed")),
            conditions=conditions,
            integrity=integrity,
            evidence=_json(evidence),
            evidence_count=len(evidence),
            version=_text(data.get("falter_version")),
        )
    )
    payload = html.encode("utf-8")
    fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as file:
        file.write(payload)
