#!/usr/bin/env python3
"""Merge <outdir>/meta.json + <outdir>/part-*.json into <outdir>/index.html.
Usage: python3 build.py <outdir> [--sort severity|none]"""
import argparse, collections, glob, html as html_mod, json, os, sys

TYPES = {'sequence', 'timeline', 'flow', 'chart', 'state'}
warn = lambda m: print('WARN:', m, file=sys.stderr)

ap = argparse.ArgumentParser()
ap.add_argument('outdir')
ap.add_argument('--sort', choices=['severity', 'none'])
a = ap.parse_args()
out = os.path.expanduser(a.outdir)

mp = os.path.join(out, 'meta.json')
meta = json.load(open(mp)) if os.path.exists(mp) else {}
if a.sort:
    meta['sort'] = a.sort

slides = []
parts = sorted(glob.glob(os.path.join(out, 'part-*.json')))
if not parts:
    sys.exit(f'no part-*.json in {out}')
for f in parts:
    data = json.load(open(f))
    if not isinstance(data, list):
        sys.exit(f'{f}: expected a JSON array of slides')
    slides += data

seen = set()
for i, s in enumerate(slides):
    sid = s.get('id') or f'#{i + 1}'
    for k in ('id', 'title'):
        if not s.get(k):
            warn(f'slide {sid}: missing {k}')
    if s.get('id') in seen:
        warn(f'duplicate id {sid}')
    seen.add(s.get('id'))
    if s.get('severity'):
        s['severity'] = str(s['severity']).upper()
    vis = ([dict(s['animation'], type='sequence')] if s.get('animation') else []) + s.get('visuals', [])
    for v in vis:
        if v.get('type') not in TYPES:
            warn(f'slide {sid}: unknown visual type {v.get("type")!r}')
        if v.get('type') == 'sequence':
            actors = set(v.get('actors', []))
            for n, st in enumerate(v.get('steps', []), 1):
                for end in ('from', 'to'):
                    if st.get(end) not in actors:
                        warn(f'slide {sid}: sequence step {n} {end}={st.get(end)!r} is not an actor')

def static_html(meta, slides):
    """No-JS fallback (Android/WhatsApp file viewers often run with JS off). JS replaces it on load."""
    e = lambda x: html_mod.escape(str(x if x is not None else ''))
    card = lambda cls, h, body: f'<div class="card {cls}"><h3>{h}</h3>{body}</div>' if body else ''
    out = ['<div class="static"><p class="nojs">⚠️ JavaScript is off in this viewer, so you get the plain version: '
           'every slide on one page, with the diagrams as numbered steps. For the animated version, open this file in Chrome or Firefox.</p>',
           f'<div class="card c-intro">' + ''.join(f'<p>{e(x)}</p>' for x in str(meta.get('intro', '')).split('\n\n') if x.strip()) + '</div>']
    for f in slides:
        b = [f'<section class="slide"><div class="slidehead s-{e(f.get("severity") or "none")}"><div class="badges">'
             + ''.join(f'<span class="{e(c)}">{e(f[k])}</span>' for k, c in (('severity', f.get('severity')), ('verdict', 'verdict'), ('area', 'area')) if f.get(k))
             + f'</div><h2>{e(f.get("emoji", ""))} {e(f.get("id"))} · {e(f.get("title"))}</h2>'
             + (f'<div class="file">📄 {e(f["file"])}</div>' if f.get('file') else '') + '</div>']
        what = (f'<div>{e(f.get("plain", ""))}</div>' if f.get('plain') else '') + (f'<p class="analogy">💡 {e(f["analogy"])}</p>' if f.get('analogy') else '') \
            + ''.join(f'<div class="callout {e(c.get("kind", "tip"))}"><div>{e(c.get("text"))}</div></div>' for c in f.get('callouts', []))
        b.append(card('c-what', '📘 What', what))
        vis = ([dict(f['animation'], type='sequence')] if f.get('animation') else []) + f.get('visuals', [])
        for v in vis:
            items = v.get('steps') if v.get('type') == 'sequence' else v.get('events') if v.get('type') == 'timeline' else None
            if items is not None:
                li = [f'{e(x.get("from"))} → {e(x.get("to"))}: ' * (v['type'] == 'sequence') + f'<b>{e(x.get("label"))}</b> — {e(x.get("note", ""))}' for x in items]
                bad = [x.get('bad') for x in items]
            else:
                notes = v.get('notes') or []
                n = {'flow': len(v.get('steps') or v.get('nodes', [])), 'chart': len(v.get('labels', [])), 'state': len(v.get('path', []))}.get(v.get('type'), 0)
                if v.get('type') == 'chart':
                    li = [f'<b>{e(l)}</b>: ' + ', '.join(f'{e(se.get("name"))} {e((se.get("values") or [None] * (i + 1))[i] if i < len(se.get("values") or []) else "")}{e(v.get("unit", ""))}' for se in v.get('series', [])) for i, l in enumerate(v.get('labels', []))]
                elif v.get('type') == 'state':
                    lab = {x['id']: x.get('label', x['id']) for x in v.get('states', [])}
                    li = [f'<b>{e(lab.get(x, x))}</b>' for x in v.get('path', [])]
                else:
                    nodes = {x['id']: x for x in v.get('nodes', [])}
                    st = [x if isinstance(x, list) else x.get('ids', []) for x in (v.get('steps') or [[x['id']] for x in v.get('nodes', [])])]
                    li = [', '.join(f'<b>{e(nodes[i].get("label", i))}</b>' for i in s_ if i in nodes) or e(', '.join(s_)) for s_ in st]
                li = [x + (f' — {e(notes[i])}' if i < len(notes) else '') for i, x in enumerate(li)]
                bad = [False] * len(li)
            b.append(card('c-vis', f'▶️ {e(v.get("title", "Steps"))}', '<ol>' + ''.join(f'<li{" style=\"color:#ffb3b3\"" if bd else ""}>{x}</li>' for x, bd in zip(li, bad)) + '</ol>'))
        t = f.get('table')
        if t:
            b.append(card('c-table', f'🧾 {e(t.get("title", "Comparison"))}', '<div class="tblwrap"><table class="cmp"><tr>' + ''.join(f'<th>{e(h)}</th>' for h in t.get('head', [])) + '</tr>'
                          + ''.join('<tr>' + ''.join(f'<td>{e(c)}</td>' for c in r) + '</tr>' for r in t.get('rows', [])) + '</table></div>'))
        if f.get('reproduce'):
            b.append(card('c-repro', '🧪 Reproduce', '<ol>' + ''.join(f'<li>{e(x)}</li>' for x in f['reproduce']) + '</ol>'))
        if f.get('impact'):
            b.append(card('c-impact', '💥 Impact', f'<div>{e(f["impact"])}</div>'))
        sc = f.get('repro_script') or []
        for x in (sc if isinstance(sc, list) else [sc]):
            x = {'code': x} if isinstance(x, str) else x
            b.append(card('c-script', f'🐧 {e(x.get("title", "Reproduce it yourself (bash)"))}', (f'<p class="hint">{e(x["note"])}</p>' if x.get('note') else '') + f'<pre>{e(x.get("code"))}</pre>'))
        if f.get('diff') or f.get('fix_explained'):
            b.append(card('c-fix', '🛠️ Fix', (f'<pre>{e(f["diff"])}</pre>' if f.get('diff') else '') + (f'<p>{e(f["fix_explained"])}</p>' if f.get('fix_explained') else '')))
        if f.get('current_code'):
            b.append(card('c-code', '📄 Current code', f'<pre>{e(f["current_code"])}</pre>'))
        out.append(''.join(b) + '</section>')
    return ''.join(out) + '</div>'


dump = lambda o: json.dumps(o, ensure_ascii=False, indent=1).replace('</', '<\\/')
tpl = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'template.html')).read()
html = tpl.replace('/*__SLIDES__*/[]', dump(slides), 1).replace('/*__META__*/{}', dump(meta), 1)
# sort here too so the no-JS page matches the JS order
if meta.get('sort', 'severity') == 'severity':
    order = {'CRITICAL': -1, 'HIGH': 0, 'MEDIUM': 1, 'LOW': 2, 'INFO': 3}
    slides = sorted(slides, key=lambda x: order.get(x.get('severity'), 9))
html = html.replace('<!--__STATIC__-->', static_html(meta, slides), 1).replace('/*__TITLE__*/', html_mod.escape(f"{meta.get('emoji', '🧭')} {meta.get('title', 'Explainer')}"))
dest = os.path.join(out, 'index.html')
open(dest, 'w').write(html)

sev = collections.Counter(s.get('severity', '-') for s in slides)
print(f'{len(slides)} slides -> {dest}')
print('severity:', ', '.join(f'{k}={v}' for k, v in sorted(sev.items())))
