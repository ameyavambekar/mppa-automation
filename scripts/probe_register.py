"""
Read-only probe of the agency Pre-Registration page (register.php).

Opens the User Manual, accepts it, lands on register.php and records the form
structure (sections, labels, fields and their limits, district list, helper
texts, script messages, element ids) plus how many elements each
RegistrationPage locator finds. Nothing is submitted.

Usage:
    python -m scripts.probe_register            # compare with the baseline
    python -m scripts.probe_register --update   # overwrite the baseline

Exit code 1 when the page differs from the baseline. A full-page screenshot and
the current snapshot go to reports/probes/.
"""
import argparse
import inspect
import json
import sys
from datetime import date
from pathlib import Path

from playwright.sync_api import sync_playwright

from pages.registration_page import RegistrationPage
from utils.portal_popup import suppress_testing_popup

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "test_data" / "page_baselines" / "register.json"
OUT_DIR = ROOT / "reports" / "probes"

DUMP_JS = r"""
() => {
  const txt = e => e ? e.textContent.replace(/\s+/g, ' ').trim() : null;
  const form = document.querySelector('#registrationForm');
  const fields = [...form.querySelectorAll('input, select, textarea, button')].map(el => {
    const lab = el.id ? document.querySelector(`label[for="${el.id}"]`) : null;
    const f = {tag: el.tagName.toLowerCase(), id: el.id, name: el.name, type: el.type,
      required: el.required, disabled: el.disabled, readonly: el.readOnly,
      maxlength: el.maxLength > 0 ? el.maxLength : null, minlength: el.minLength > 0 ? el.minLength : null,
      pattern: el.pattern || null, accept: el.accept || null, placeholder: el.placeholder || null,
      value: (['radio', 'checkbox'].includes(el.type) || el.tagName === 'BUTTON') ? el.value : null,
      label: txt(lab), text: el.tagName === 'BUTTON' ? txt(el) : null,
      visible: !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length),
      onclick: el.getAttribute('onclick'), oninput: el.getAttribute('oninput'), onchange: el.getAttribute('onchange')};
    return Object.fromEntries(Object.entries(f).filter(([, v]) => v !== null && v !== false && v !== ''));
  });
  const selects = {};
  form.querySelectorAll('select').forEach(s => selects[s.id || s.name] = [...s.options].map(o => `${o.value}: ${txt(o)}`));
  const scripts = [...document.querySelectorAll('script:not([src])')].map(s => s.textContent).join('\n');
  const strings = [...new Set([...scripts.matchAll(/(['"`])((?:(?!\1)[^\\\n]|\\.){12,300})\1/g)]
    .map(m => m[2]).filter(s => /[a-z] [a-z]/i.test(s)))].sort();
  return {
    title: document.title,
    headings: [...document.querySelectorAll('h1, h2, h3')].map(txt),
    form: {action: form.getAttribute('action'), method: form.method, enctype: form.enctype},
    sections: [...form.querySelectorAll('.section-header')].map(txt),
    labels: [...form.querySelectorAll('label')].map(txt),
    fields, selects,
    helpers: [...document.querySelectorAll('#registrationForm .helper-text, .reg-doc-note')]
      .map(e => (e.id ? `#${e.id}: ` : '') + txt(e)),
    script_messages: strings,
    ids: [...document.querySelectorAll('[id]')].map(e => e.id).sort(),
    external_scripts: [...document.querySelectorAll('script[src]')].map(s => s.getAttribute('src')),
    footer: txt(document.querySelector('footer')),
  };
}
"""


def snapshot() -> tuple[dict, bytes]:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = suppress_testing_popup(browser.new_context())
        page = context.new_page()
        reg = RegistrationPage(page)
        reg.open_user_manual()
        manual = page.evaluate(
            "() => (document.querySelector('#manualScroll') || document.body).textContent.replace(/\\s+/g, ' ').trim()"
        )
        reg.accept_manual_and_proceed()
        page.wait_for_selector("#registrationForm", timeout=15000)
        page.wait_for_timeout(1500)
        data = page.evaluate(DUMP_JS)
        data["user_manual_text"] = manual
        data["locator_counts"] = {
            name: getattr(reg, name).count()
            for name, attr in inspect.getmembers(type(reg))
            if isinstance(attr, property) and not name.startswith("manual_")
        }
        shot = page.screenshot(full_page=True)
        browser.close()
    return data, shot


def _field_key(f: dict) -> str:
    return f.get("id") or f.get("name", "") + (f"={f['value']}" if "value" in f else "") or f"{f['tag']}:{f.get('text', '')}"


def diff(old: dict, new: dict) -> list[str]:
    out = []
    for key in sorted(set(old) | set(new)):
        a, b = old.get(key), new.get(key)
        if a == b:
            continue
        if key == "fields":
            fa = {_field_key(f): f for f in a or []}
            fb = {_field_key(f): f for f in b or []}
            for k in fa.keys() - fb.keys():
                out.append(f"fields: removed {k}")
            for k in fb.keys() - fa.keys():
                out.append(f"fields: added {k} {fb[k]}")
            for k in fa.keys() & fb.keys():
                for attr in sorted(set(fa[k]) | set(fb[k])):
                    if fa[k].get(attr) != fb[k].get(attr):
                        out.append(f"fields: {k}.{attr}: {fa[k].get(attr)!r} -> {fb[k].get(attr)!r}")
            if [_field_key(f) for f in a or []] != [_field_key(f) for f in b or []] and not out[-1:]:
                out.append("fields: order changed")
        elif isinstance(a, dict) and isinstance(b, dict):
            for k in sorted(set(a) | set(b)):
                va, vb = a.get(k), b.get(k)
                if va == vb:
                    continue
                if isinstance(va, list) and isinstance(vb, list):
                    out += [f"{key}.{k}: removed {x!r}" for x in va if x not in vb]
                    out += [f"{key}.{k}: added {x!r}" for x in vb if x not in va]
                    if sorted(va) == sorted(vb):
                        out.append(f"{key}.{k}: order changed")
                else:
                    out.append(f"{key}.{k}: {va!r} -> {vb!r}")
        elif isinstance(a, list) and isinstance(b, list):
            removed = [x for x in a if x not in b]
            added = [x for x in b if x not in a]
            out += [f"{key}: removed {x!r}" for x in removed]
            out += [f"{key}: added {x!r}" for x in added]
            if not removed and not added:
                out.append(f"{key}: order changed")
        else:
            out.append(f"{key}: {a!r} -> {b!r}")
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--update", action="store_true", help="overwrite the baseline with the current page")
    args = parser.parse_args()

    data, shot = snapshot()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = date.today().isoformat()
    (OUT_DIR / f"register_{stamp}.json").write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    (OUT_DIR / f"register_{stamp}.png").write_bytes(shot)

    if args.update or not BASELINE.exists():
        BASELINE.parent.mkdir(parents=True, exist_ok=True)
        BASELINE.write_text(json.dumps({"captured": stamp, **data}, indent=1, ensure_ascii=False) + "\n",
                            encoding="utf-8")
        print(f"Baseline written: {BASELINE.relative_to(ROOT)}")
        return 0

    base = json.loads(BASELINE.read_text(encoding="utf-8"))
    captured = base.pop("captured", "?")
    changes = diff(base, data)
    if not changes:
        print(f"register.php matches the baseline captured {captured}.")
        return 0
    print(f"register.php differs from the baseline captured {captured} ({len(changes)} changes):")
    for line in changes:
        print("  -", line)
    return 1


if __name__ == "__main__":
    sys.exit(main())
