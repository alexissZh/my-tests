# -*- coding: utf-8 -*-
"""
Тренажёр для подготовки к диагностической работе (Streamlit, бесплатно).

Что умеет:
  * Тесты (по темам или все темы сразу) - вопросы и варианты ответов перемешиваются
  * Определения (открытые вопросы) - вводите ответ, программа сверяет
  * Соотнесение (последовательности, таблицы) - выбираете из списков
  * Задачи - вводите только итоговый ответ (число или короткий текст)
  * Эссе - пишете текст, программа проверяет полноту ключевых понятий
Каждый запуск перемешивает задания заново. Никаких платных сервисов не нужно.

Файлы с данными лежат рядом с app.py (в корне репозитория):
  *.txt  - тесты по темам, "определения.txt", "эссе.txt"
  задачи.json, соотнесение.json, папка images/
"""
import base64
import difflib
import html
import json
import math
import os
import random
import re
import time
from collections import Counter

import streamlit as st

BASE = os.path.dirname(os.path.abspath(__file__))
IMG_DIR = os.path.join(BASE, "images")
IMG_RE = re.compile(r"\[рисунок/формула#(\w+)\]")


# =====================================================================
#  ОБЩИЕ УТИЛИТЫ
# =====================================================================
def norm(s):
    """Нижний регистр, ё->е, только буквы/цифры."""
    s = (s or "").lower().replace("ё", "е")
    s = re.sub(r"[^0-9a-zа-я]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def clean_markers(s):
    return IMG_RE.sub("", s or "").strip()


def latin_ratio(s):
    letters = re.findall(r"[A-Za-zА-Яа-яЁё]", s or "")
    if not letters:
        return 0.0
    return len(re.findall(r"[A-Za-z]", s)) / len(letters)


def show_text(text):
    """Показывает обычный текст без markdown-разметки, с переносами строк."""
    st.markdown(
        "<div style='white-space:pre-wrap'>%s</div>" % html.escape(text or ""),
        unsafe_allow_html=True,
    )


# =====================================================================
#  ПОИСК И РАЗБОР ФАЙЛОВ
# =====================================================================
def find_files():
    tests, defs, essays, tasks, matching = [], [], [], [], []
    for root, dirs, files in os.walk(BASE):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != "images" and d != "__pycache__"]
        for f in sorted(files):
            low = f.lower()
            path = os.path.join(root, f)
            rel = os.path.relpath(path, BASE)
            if low.endswith(".txt"):
                if low in ("requirements.txt",) or "соотнес" in low:
                    continue
                if "определен" in low:
                    defs.append(rel)
                elif "эссе" in low:
                    essays.append(rel)
                else:
                    tests.append(rel)
            elif low.endswith(".json"):
                if "задач" in low:
                    tasks.append(rel)
                elif "соотнес" in low:
                    matching.append(rel)
    return dict(tests=sorted(tests), defs=defs, essays=essays, tasks=tasks, matching=matching)


def read_file(rel):
    with open(os.path.join(BASE, rel), "r", encoding="utf-8") as f:
        return f.read()


def split_key(text):
    parts = re.split(r"(?im)^\s*Answer Key\s*$", text, maxsplit=1)
    main = parts[0]
    key = parts[1] if len(parts) > 1 else ""
    return main, key


def numbered(lines, pattern):
    """
    Делит строки на блоки по номерам 1, 2, 3 ... строго по порядку.
    Номер, нарушающий порядок (например, список 1. 2. 3. внутри вопроса),
    считается продолжением текста.
    Возвращает dict {номер: [строки]}.
    """
    blocks, cur, expected = {}, None, 1
    rx = re.compile(pattern)
    for line in lines:
        m = rx.match(line)
        if m and int(m.group(1)) == expected:
            cur = expected
            blocks[cur] = [m.group(2)]
            expected += 1
        elif cur is not None:
            blocks[cur].append(line.rstrip())
    return blocks


@st.cache_data(show_spinner=False)
def parse_tests(text):
    """Тесты: возвращает список {'q', 'opts': [(буква, текст)], 'correct': [буквы]}."""
    main, key = split_key(text)
    # --- ключ
    answers = {}
    for n, blk in numbered(key.split("\n"), r"^\s*(\d+)\s*-\s*(.*)$").items():
        answers[n] = re.findall(r"\(([a-z])\)", " ".join(blk).lower())
    # --- вопросы
    items = []
    cur, expected = None, 1
    for raw in main.split("\n"):
        line = raw.strip()
        if not line or line.startswith("SUBJECT:") or line.startswith("SECTION"):
            continue
        m = re.match(r"^(\d+)\.\s+(.*)$", line)
        if m and int(m.group(1)) == expected:
            cur = {"n": expected, "q": m.group(2), "opts": []}
            items.append(cur)
            expected += 1
            continue
        if cur is None:
            continue
        mo = re.match(r"^\(([a-z])\)\s*(.*)$", line)
        if mo:
            cur["opts"].append([mo.group(1), mo.group(2)])
        elif cur["opts"]:
            cur["opts"][-1][1] += " " + line
        else:
            cur["q"] += " " + line
    result = []
    for it in items:
        corr = answers.get(it["n"], [])
        if len(it["opts"]) >= 2 and corr:
            result.append({"q": it["q"], "opts": [tuple(o) for o in it["opts"]], "correct": corr})
    return result


@st.cache_data(show_spinner=False)
def parse_qa(text):
    """Определения и эссе: список {'q': вопрос, 'a': ответ (может быть многострочным)}."""
    main, key = split_key(text)
    qs = {}
    started = False
    cur, expected = None, 1
    for raw in main.split("\n"):
        line = raw.rstrip()
        if line.startswith("SUBJECT:") or line.startswith("SECTION"):
            continue
        m = re.match(r"^(\d+)\.\s+(.*)$", line.strip())
        if m and int(m.group(1)) == expected:
            cur = expected
            qs[cur] = [m.group(2)]
            expected += 1
            started = True
        elif started and cur is not None:
            qs[cur].append(line.strip())
    ans = numbered([l for l in key.split("\n")], r"^\s*(\d+)\s*-\s*(.*)$")
    out = []
    for n in sorted(qs):
        if n in ans:
            q = "\n".join(x for x in qs[n]).strip()
            a = "\n".join(ans[n]).strip()
            out.append({"q": q, "a": a})
    return out


@st.cache_data(show_spinner=False)
def load_json(rel):
    with open(os.path.join(BASE, rel), "r", encoding="utf-8") as f:
        return json.load(f)


# =====================================================================
#  ПРОВЕРКА КОРОТКИХ ОТВЕТОВ (определения, часть задач)
# =====================================================================
def answer_variants(ans):
    """Первая строка ключа; варианты разделены ' / '. Скобочные пояснения необязательны."""
    first = ans.split("\n")[0].strip()
    vs = [v.strip() for v in re.split(r"\s+/\s+", first) if v.strip()]
    if not vs:
        vs = [first]
    extra = []
    for v in vs:
        no_par = re.sub(r"\([^)]*\)", " ", v).strip()
        if no_par and no_par != v:
            extra.append(no_par)
    return vs + extra


def check_short(user, variants):
    u = norm(user)
    if not u:
        return False
    for v in variants:
        n = norm(v)
        if not n:
            continue
        if u == n:
            return True
        if sorted(u.split()) == sorted(n.split()):
            return True
        if difflib.SequenceMatcher(None, u, n).ratio() >= 0.88:
            return True
        if len(n) >= 4 and n in u and len(u) <= len(n) * 2 + 6:
            return True
    return False


# =====================================================================
#  ПРОВЕРКА ЧИСЛОВЫХ ОТВЕТОВ (задачи)
# =====================================================================
_NUM_RE = re.compile(
    r"(?<![A-Za-zА-Яа-яЁё_])\d{1,3}(?:[ \u00a0]\d{3})+(?:[.,]\d+)?"
    r"|(?<![A-Za-zА-Яа-яЁё_\d])\d+(?:[.,]\d+)?"
)


def parse_numbers(s):
    nums = []
    for m in _NUM_RE.finditer(s or ""):
        t = m.group(0).replace("\u00a0", "").replace(" ", "").replace(",", ".")
        try:
            nums.append(float(t))
        except ValueError:
            pass
    return nums


def expected_numbers(ans):
    """Числа из итогового ответа: берём то, что после '=' и слов 'составит/равна/...'."""
    ans = clean_markers(ans)
    marked, plain = [], []
    for seg in re.split(r";|,\s|\.\s", ans):
        s = seg
        has = False
        if "=" in s:
            s = s.split("=")[-1]
            has = True
        for kw in ("составит", "составляет", "равна", "равен", "равно", "примерно"):
            if kw in s:
                s = s.split(kw)[-1]
                has = True
        (marked if has else plain).extend(parse_numbers(s))
    return marked if marked else plain


def check_numeric(user, expected):
    got = parse_numbers(user)
    pool = list(got)
    missing = []
    for e in expected:
        hit = None
        for i, g in enumerate(pool):
            tol = max(1e-9, abs(e) * 0.015)
            if abs(g - e) <= tol:
                hit = i
                break
        if hit is None:
            missing.append(e)
        else:
            pool.pop(hit)
    return len(missing) == 0, missing


def fmt_num(x):
    if abs(x - round(x)) < 1e-9:
        return str(int(round(x)))
    if abs(x) < 1e-3:
        return ("%.10f" % x).rstrip("0").replace(".", ",")
    return ("%.6g" % x).replace(".", ",")


# =====================================================================
#  ПРОВЕРКА ЭССЕ И РАЗВЁРНУТЫХ ОТВЕТОВ (по ключевым понятиям)
# =====================================================================
STOP = set(
    "это как так что для или при его ее их над под без также который которые которая которых "
    "тоже быть есть были будет можно нужно очень если между более менее только этот эта эти того "
    "этой всех все этом свою свои своих чтобы когда тогда потому поэтому такой такие таким такая "
    "один одна одно нет они она оно его чем вот еще уже после перед через даже либо либо ним них "
    "для или еще тем том там тут где куда откуда всего всей всем всего".split()
)


def tokens(s):
    return [w for w in norm(clean_markers(s)).split() if len(w) >= 4 and w not in STOP]


def stem5(w):
    return w[:5] if len(w) > 5 else w


def words_match(a, b):
    n = min(len(a), len(b))
    cp = 0
    for x, y in zip(a, b):
        if x != y:
            break
        cp += 1
    return cp >= max(3, min(5, n - 1))


def key_terms(sample, question="", corpus_idf=None, top=25):
    toks = tokens(sample)
    qstems = {stem5(w) for w in tokens(question)}
    groups = {}
    for w in toks:
        s = stem5(w)
        if s in qstems:
            continue
        g = groups.setdefault(s, Counter())
        g[w] += 1
    scored = []
    for s, g in groups.items():
        tf = sum(g.values())
        idf = (corpus_idf or {}).get(s, 1.0)
        scored.append((tf * idf, g.most_common(1)[0][0]))
    scored.sort(reverse=True)
    k = min(top, max(6, int(len(scored) * 0.45)))
    return scored[:k]


def build_idf(samples):
    df = Counter()
    for t in samples:
        for s in {stem5(w) for w in tokens(t)}:
            df[s] += 1
    n = max(1, len(samples))
    return {s: math.log((n + 1) / (c + 1)) + 1.0 for s, c in df.items()}


def check_text(user, sample, question="", idf=None):
    terms = key_terms(sample, question, idf)
    utoks = tokens(user)
    found, missing = [], []
    total = sum(w for w, _ in terms) or 1.0
    got = 0.0
    for weight, word in terms:
        if any(words_match(word, u) for u in utoks):
            found.append(word)
            got += weight
        else:
            missing.append(word)
    return {
        "coverage": got / total,
        "found": found,
        "missing": missing,
        "n_user": len(user.split()),
        "n_sample": len(sample.split()),
    }


# =====================================================================
#  КАРТИНКИ И ТАБЛИЦЫ В ЗАДАЧАХ (HTML)
# =====================================================================
@st.cache_data(show_spinner=False)
def img_b64(key):
    path = os.path.join(IMG_DIR, key + ".png")
    if not os.path.exists(path):
        return None, 0
    try:
        from PIL import Image

        w = Image.open(path).size[0]
    except Exception:
        w = 300
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode(), w


def rich_html(text):
    """Текст с метками картинок -> HTML (картинки встроены в строку)."""
    parts = IMG_RE.split(text or "")
    out = []
    for i, p in enumerate(parts):
        if i % 2 == 0:
            out.append(html.escape(p).replace("\n", "<br>"))
        else:
            b64, w = img_b64(p)
            if not b64:
                out.append("[рисунок]")
            elif w >= 300:
                out.append("<img src='data:image/png;base64,%s' style='max-width:46%%;margin:4px;vertical-align:top'>" % b64)
            else:
                out.append("<img src='data:image/png;base64,%s' style='vertical-align:middle'>" % b64)
    return "".join(out)


def blocks_html(blocks):
    h = []
    for b in blocks:
        if b["k"] == "p":
            h.append("<p style='margin:0 0 6px 0'>%s</p>" % rich_html(b["t"]))
        else:
            rows = []
            for r in b["rows"]:
                rows.append("<tr>%s</tr>" % "".join("<td style='border:1px solid #888;padding:3px 6px;vertical-align:top'>%s</td>" % rich_html(c) for c in r))
            h.append("<table style='border-collapse:collapse;font-size:0.9em;margin:6px 0'>%s</table>" % "".join(rows))
    return "".join(h)


def show_blocks(blocks):
    st.markdown(blocks_html(blocks), unsafe_allow_html=True)


# =====================================================================
#  ЗАПУСК И ХОД ПРОХОЖДЕНИЯ
# =====================================================================
def new_run(kind, title, items):
    st.session_state["run"] = {
        "kind": kind,
        "title": title,
        "items": items,
        "i": 0,
        "res": {},
        "id": random.randint(1, 10**9),
    }


def build_items(kind, files, sel, limit, dedup):
    items = []
    if kind == "tests":
        paths = files["tests"] if sel == "ALL" else [sel]
        seen = set()
        for p in paths:
            for it in parse_tests(read_file(p)):
                sig = norm(it["q"]) + "|" + "|".join(sorted(norm(t) for _, t in it["opts"]))
                if dedup and sig in seen:
                    continue
                seen.add(sig)
                it = dict(it)
                it["perm"] = random.sample(range(len(it["opts"])), len(it["opts"]))
                it["topic"] = os.path.splitext(os.path.basename(p))[0]
                items.append(it)
    elif kind == "defs":
        seen = set()
        for p in files["defs"]:
            for it in parse_qa(read_file(p)):
                if dedup and norm(it["q"]) in seen:
                    continue
                seen.add(norm(it["q"]))
                items.append(dict(it))
    elif kind == "essay":
        qa = []
        for p in files["essays"]:
            qa += parse_qa(read_file(p))
        idf = build_idf([x["a"] for x in qa])
        for it in qa:
            d = dict(it)
            d["idf"] = idf
            items.append(d)
    elif kind == "tasks":
        for p in files["tasks"]:
            items += [dict(x) for x in load_json(p)]
    elif kind == "match":
        for p in files["matching"]:
            for x in load_json(p):
                x = dict(x)
                x["perm"] = random.sample(range(len(x.get("items") or x.get("options") or [1])), len(x.get("items") or x.get("options") or [1]))
                items.append(x)
    random.shuffle(items)
    if limit and limit > 0:
        items = items[:limit]
    return items


def goto_next(run):
    run["i"] += 1
    st.rerun()


def feedback(ok, text_ok="Верно!", text_bad="Неверно."):
    if ok:
        st.success("✅ " + text_ok)
    else:
        st.error("❌ " + text_bad)


def next_button(run, i):
    last = i >= len(run["items"]) - 1
    if st.button("Дальше ➡" if not last else "Показать итоги 🏁", key="next_%s_%s" % (run["id"], i), type="primary"):
        goto_next(run)


def override_buttons(run, i, key):
    """Если программа ошиблась в оценке - можно исправить вручную."""
    r = run["res"][i]
    if r["ok"] is False:
        if st.button("Засчитать мне как верный", key="ovr_%s" % key):
            r["ok"] = True
            st.rerun()


# ---------------------------------------------------------------- тесты
def play_test(run, i, item):
    key = "%s_%s" % (run["id"], i)
    done = i in run["res"]
    st.caption("Тема: %s" % item["topic"])
    show_text(item["q"])
    opts = item["opts"]
    perm = item["perm"]
    correct = set(item["correct"])
    multi = len(correct) > 1
    chosen = set()
    if multi:
        st.write("*Выберите все верные варианты:*")
        for k in perm:
            letter, text = opts[k]
            if st.checkbox(text, key="cb_%s_%s" % (key, letter), disabled=done):
                chosen.add(letter)
    else:
        idx = st.radio(
            "Выберите ответ:",
            perm,
            format_func=lambda k: opts[k][1],
            index=None,
            key="rd_%s" % key,
            disabled=done,
            label_visibility="collapsed",
        )
        if idx is not None:
            chosen.add(opts[idx][0])
    if not done:
        if st.button("Проверить", key="chk_%s" % key):
            if not chosen:
                st.warning("Сначала выберите ответ.")
            else:
                run["res"][i] = {"ok": chosen == correct, "chosen": sorted(chosen)}
                st.rerun()
    else:
        r = run["res"][i]
        right = [t for l, t in opts if l in correct]
        if r["ok"]:
            st.success("✅ Верно!")
        else:
            st.error("❌ Неверно.")
            st.markdown("**Правильно:** " + "; ".join(html.escape(x) for x in right), unsafe_allow_html=True)
        override_buttons(run, i, key)
        next_button(run, i)


# ---------------------------------------------------------------- определения
def play_defs(run, i, item):
    key = "%s_%s" % (run["id"], i)
    done = i in run["res"]
    show_text(item["q"])
    with st.form("f_%s" % key):
        val = st.text_input("Ваш ответ", key="in_%s" % key, disabled=done)
        sub = st.form_submit_button("Проверить", disabled=done)
    if sub and not done:
        ok = check_short(val, answer_variants(item["a"]))
        run["res"][i] = {"ok": ok, "user": val}
        st.rerun()
    if done:
        r = run["res"][i]
        feedback(r["ok"], "Верно!", "Не совпало с ключом.")
        st.markdown("**Ответ из ключа:**")
        show_text(item["a"])
        override_buttons(run, i, key)
        next_button(run, i)
    else:
        if st.button("Не знаю, показать ответ", key="skip_%s" % key):
            run["res"][i] = {"ok": False, "user": ""}
            st.rerun()


# ---------------------------------------------------------------- соотнесение
def play_match(run, i, item):
    key = "%s_%s" % (run["id"], i)
    done = i in run["res"]
    t = item["type"]
    st.markdown("**%s**" % html.escape(item["prompt"]).replace("\n\n", "<br><br>"), unsafe_allow_html=True)
    if t == "sequence":
        its = item["items"]
        labels = {k: "%s. %s" % ("АБВГДЕЖЗ"[n], its[k]) for n, k in enumerate(item["perm"])}
        for k in item["perm"]:
            st.write(labels[k])
        st.write("*Расставьте по порядку (что идёт первым, вторым и т.д.):*")
        picks = []
        for step in range(len(its)):
            p = st.selectbox(
                "Шаг %d" % (step + 1),
                [None] + list(item["perm"]),
                format_func=lambda k: "—" if k is None else labels[k].split(".")[0],
                key="sq_%s_%d" % (key, step),
                disabled=done,
            )
            picks.append(p)
        if not done and st.button("Проверить", key="chk_%s" % key):
            ok = picks == list(item["order"])
            run["res"][i] = {"ok": ok}
            st.rerun()
        if done:
            r = run["res"][i]
            feedback(r["ok"], "Верно!", "Порядок неверный.")
            st.markdown("**Правильный порядок:**")
            for n, k in enumerate(item["order"], 1):
                st.write("%d. %s" % (n, its[k]))
    elif t == "choice":
        opts = item["options"]
        idx = st.radio("Вариант", item["perm"], format_func=lambda k: opts[k], index=None, key="rd_%s" % key, disabled=done)
        if not done and st.button("Проверить", key="chk_%s" % key):
            if idx is None:
                st.warning("Сначала выберите вариант.")
            else:
                run["res"][i] = {"ok": idx == item["correct"]}
                st.rerun()
        if done:
            r = run["res"][i]
            feedback(r["ok"], "Верно!", "Неверно.")
            st.markdown("**Правильный вариант:** " + html.escape(opts[item["correct"]]), unsafe_allow_html=True)
    elif t == "table":
        if item.get("variants"):
            st.write("*Варианты для выбора:*")
            for v in item["variants"]:
                st.write("• " + v)
        hdr = item["fill_headers"]
        rnd = random.Random(run["id"] + i)
        chs = []
        for c in item["choices"]:
            c = list(c)
            if len(c) > 2:
                rnd.shuffle(c)
            chs.append(c)
        answers_given = {}
        for ri, row in enumerate(item["rows"]):
            st.markdown("<div style='margin-top:8px'><b>%s</b></div>" % html.escape(" — ".join(row)), unsafe_allow_html=True)
            cols = st.columns(len(hdr))
            for ci, h in enumerate(hdr):
                with cols[ci]:
                    k2 = "tb_%s_%d_%d" % (key, ri, ci)
                    if len(chs[ci]) <= 3:
                        v = st.radio(h, chs[ci], index=None, key=k2, horizontal=True, disabled=done)
                    else:
                        v = st.selectbox(h, [None] + chs[ci], format_func=lambda x: "—" if x is None else x, key=k2, disabled=done)
                    answers_given[(ri, ci)] = v
        if not done and st.button("Проверить", key="chk_%s" % key):
            good = sum(1 for (ri, ci), v in answers_given.items() if v == item["answers"][ri][ci])
            total = len(answers_given)
            run["res"][i] = {"ok": good == total, "good": good, "total": total}
            st.rerun()
        if done:
            r = run["res"][i]
            if r["ok"]:
                st.success("✅ Всё верно!")
            else:
                st.error("❌ Верно %d из %d." % (r["good"], r["total"]))
            st.markdown("**Правильные ответы:**")
            for ri, row in enumerate(item["rows"]):
                st.markdown(
                    "<div style='margin-bottom:4px'><b>%s</b> → %s</div>"
                    % (html.escape(" — ".join(row)[:160]), html.escape(" | ".join(item["answers"][ri]))),
                    unsafe_allow_html=True,
                )
    if done:
        override_buttons(run, i, key)
        next_button(run, i)


# ---------------------------------------------------------------- задачи
def task_mode(t):
    if t.get("mode"):
        return t["mode"]
    sa = clean_markers(t.get("answer", ""))
    if not sa.strip() or latin_ratio(sa) > 0.5:
        return "manual"
    if expected_numbers(sa) and len(sa) <= 220:
        return "numeric"
    if len(sa) <= 70 and len(sa.split()) <= 8:
        return "short"
    return "text"


def play_task(run, i, t):
    key = "%s_%s" % (run["id"], i)
    done = i in run["res"]
    mode = task_mode(t)
    st.caption("Задача (%s)" % t.get("source", ""))
    show_blocks(t["cond"])
    if mode in ("numeric", "short"):
        hint = "Введите только итоговый ответ" + (" (число; единицы измерения можно не писать)." if mode == "numeric" else ".")
        with st.form("f_%s" % key):
            val = st.text_input(hint, key="in_%s" % key, disabled=done)
            sub = st.form_submit_button("Проверить", disabled=done)
        if sub and not done:
            if mode == "numeric":
                exp = expected_numbers(t["answer"])
                ok, miss = check_numeric(val, exp)
                run["res"][i] = {"ok": ok, "miss": miss}
            else:
                ok = check_short(val, t.get("accept") or answer_variants(clean_markers(t["answer"])))
                run["res"][i] = {"ok": ok}
            st.rerun()
        if not done and st.button("Не знаю, показать решение", key="skip_%s" % key):
            run["res"][i] = {"ok": False, "miss": []}
            st.rerun()
    elif mode == "text":
        st.write("*Опишите ответ своими словами (проверка по ключевым понятиям):*")
        with st.form("f_%s" % key):
            val = st.text_area("Ваш ответ", key="in_%s" % key, height=160, disabled=done)
            sub = st.form_submit_button("Проверить", disabled=done)
        if sub and not done:
            ref = clean_markers(t["answer"]) + " " + " ".join(clean_markers(b.get("t", "")) for b in t["solution"] if b["k"] == "p")
            res = check_text(val, ref, " ".join(b.get("t", "") for b in t["cond"] if b["k"] == "p"))
            run["res"][i] = {"ok": res["coverage"] >= 0.5, "text": res}
            st.rerun()
        if not done and st.button("Не знаю, показать решение", key="skip_%s" % key):
            run["res"][i] = {"ok": False}
            st.rerun()
    else:  # manual
        st.info("Для этой задачи ответ не проверяется автоматически. Подумайте, потом откройте решение и оцените себя сами.")
        if not done:
            if st.button("Показать решение", key="show_%s" % key):
                run["res"][i] = {"ok": None}
                st.rerun()
    if done:
        r = run["res"][i]
        if mode == "manual":
            pass
        elif mode == "numeric":
            if r["ok"]:
                st.success("✅ Верно!")
            elif r.get("miss"):
                st.error("❌ Не нашёл в вашем ответе: " + ", ".join(fmt_num(x) for x in r["miss"]))
            else:
                st.error("❌ Решение открыто без ответа.")
        elif mode == "text" and r.get("text"):
            c = r["text"]
            pct = int(round(c["coverage"] * 100))
            (st.success if r["ok"] else st.warning)("Полнота ключевых понятий: %d%%" % pct)
            if c["missing"]:
                st.write("Не хватает понятий: " + ", ".join(c["missing"]))
        elif r["ok"] is not None:
            feedback(r["ok"], "Верно!", "Не совпало с ключом.")
        st.markdown("**Итоговый ответ из ключа:**")
        st.markdown("<div>%s</div>" % rich_html(t["answer"]), unsafe_allow_html=True)
        with st.expander("Полное решение", expanded=(mode in ("manual", "text"))):
            show_blocks(t["solution"])
        if mode == "manual":
            c1, c2, _ = st.columns([1, 1, 3])
            if r["ok"] is None:
                if c1.button("✅ Я ответил(а) верно", key="mv_%s" % key):
                    r["ok"] = True
                    st.rerun()
                if c2.button("❌ Не совсем", key="mx_%s" % key):
                    r["ok"] = False
                    st.rerun()
            else:
                feedback(r["ok"], "Записано: верно", "Записано: нужно повторить")
                next_button(run, i)
        else:
            override_buttons(run, i, key)
            next_button(run, i)


# ---------------------------------------------------------------- эссе
def play_essay(run, i, item):
    key = "%s_%s" % (run["id"], i)
    done = i in run["res"]
    st.markdown("**Тема эссе:**")
    show_text(item["q"])
    with st.form("f_%s" % key):
        val = st.text_area("Напишите эссе", key="in_%s" % key, height=320, disabled=done)
        sub = st.form_submit_button("Проверить", disabled=done)
    if sub and not done:
        if len(val.split()) < min(15, max(3, len(item["a"].split()) // 2)):
            st.warning("Слишком коротко - напишите хотя бы несколько предложений.")
        else:
            res = check_text(val, item["a"], item["q"], item.get("idf"))
            run["res"][i] = {"ok": res["coverage"] >= 0.5, "text": res, "user": val}
            st.rerun()
    if not done and st.button("Пропустить и посмотреть примерный ответ", key="skip_%s" % key):
        run["res"][i] = {"ok": False, "text": None, "user": ""}
        st.rerun()
    if done:
        r = run["res"][i]
        c = r.get("text")
        if c:
            pct = int(round(c["coverage"] * 100))
            st.progress(min(1.0, c["coverage"]))
            if pct >= 70:
                st.success("Отлично: покрыто %d%% ключевых понятий." % pct)
            elif pct >= 45:
                st.warning("Неплохо: покрыто %d%% ключевых понятий, есть что добавить." % pct)
            else:
                st.error("Слабо: покрыто %d%% ключевых понятий." % pct)
            if c["found"]:
                st.write("✅ Есть: " + ", ".join(c["found"]))
            if c["missing"]:
                st.write("➕ Не хватает: " + ", ".join(c["missing"]))
            if c["n_user"] < c["n_sample"] * 0.4:
                st.info("Ваш текст заметно короче примерного ответа (%d и %d слов)." % (c["n_user"], c["n_sample"]))
            st.caption(
                "Автопроверка оценивает полноту ключевых понятий, а не качество рассуждений и не фактическую точность. "
                "Сверьтесь с примерным ответом ниже."
            )
        with st.expander("Примерный ответ", expanded=True):
            show_text(item["a"])
        override_buttons(run, i, key)
        next_button(run, i)


# =====================================================================
#  ВАРИАНТ (пробная работа из разных видов заданий)
# =====================================================================
EXAM_SECTIONS = [
    ("tests", "Часть 1. Тестовые задания", "tests"),
    ("defs", "Часть 2. Определения", "defs"),
    ("match", "Часть 3. Соотнесение и последовательности", "matching"),
    ("tasks", "Часть 4. Задачи", "tasks"),
    ("essay", "Часть 5. Эссе", "essays"),
]


def build_exam(files, counts, limit_min):
    secs = []
    for kind, title, need in EXAM_SECTIONS:
        n = int(counts.get(kind, 0))
        if n <= 0 or not files[need]:
            continue
        items = build_items(kind, files, "ALL", n, True)
        if items:
            secs.append({"kind": kind, "title": title, "items": items})
    return {
        "id": random.randint(1, 10**9),
        "sections": secs,
        "start": time.time(),
        "limit": int(limit_min),
        "counts": dict(counts),
        "result": None,
    }


# ---- отрисовка заданий (без кнопок проверки, ответы собираются в конце)
def ex_test(item, key):
    show_text(item["q"])
    opts, perm = item["opts"], item["perm"]
    multi = len(item["correct"]) > 1
    chosen = set()
    if multi:
        st.write("*Выберите все верные варианты:*")
        for k in perm:
            if st.checkbox(opts[k][1], key="%s_%s" % (key, opts[k][0])):
                chosen.add(opts[k][0])
    else:
        idx = st.radio("Ответ", perm, format_func=lambda k: opts[k][1], index=None, key=key, label_visibility="collapsed")
        if idx is not None:
            chosen.add(opts[idx][0])
    return chosen


def ex_defs(item, key):
    show_text(item["q"])
    return st.text_input("Ваш ответ", key=key)


def ex_match(item, key, seed):
    t = item["type"]
    st.markdown("**%s**" % html.escape(item["prompt"]).replace("\n\n", "<br><br>"), unsafe_allow_html=True)
    if t == "sequence":
        its = item["items"]
        labels = {k: "%s. %s" % ("АБВГДЕЖЗ"[n], its[k]) for n, k in enumerate(item["perm"])}
        for k in item["perm"]:
            st.write(labels[k])
        picks = []
        for step in range(len(its)):
            picks.append(
                st.selectbox(
                    "Шаг %d" % (step + 1),
                    [None] + list(item["perm"]),
                    format_func=lambda k: "—" if k is None else labels[k].split(".")[0],
                    key="%s_%d" % (key, step),
                )
            )
        return picks
    if t == "choice":
        opts = item["options"]
        return st.radio("Вариант", item["perm"], format_func=lambda k: opts[k], index=None, key=key)
    given = {}
    if item.get("variants"):
        st.write("*Варианты для выбора:*")
        for v in item["variants"]:
            st.write("• " + v)
    hdr = item["fill_headers"]
    rnd = random.Random(seed)
    chs = []
    for c in item["choices"]:
        c = list(c)
        if len(c) > 2:
            rnd.shuffle(c)
        chs.append(c)
    for ri, row in enumerate(item["rows"]):
        st.markdown("<div style='margin-top:8px'><b>%s</b></div>" % html.escape(" — ".join(row)), unsafe_allow_html=True)
        cols = st.columns(len(hdr))
        for ci, h in enumerate(hdr):
            with cols[ci]:
                k2 = "%s_%d_%d" % (key, ri, ci)
                if len(chs[ci]) <= 3:
                    v = st.radio(h, chs[ci], index=None, key=k2, horizontal=True)
                else:
                    v = st.selectbox(h, [None] + chs[ci], format_func=lambda x: "—" if x is None else x, key=k2)
                given[(ri, ci)] = v
    return given


def ex_task(t, key):
    st.caption("Задача (%s)" % t.get("source", ""))
    show_blocks(t["cond"])
    mode = task_mode(t)
    if mode in ("numeric", "short"):
        return st.text_input("Только итоговый ответ", key=key)
    if mode == "text":
        return st.text_area("Ваш ответ (своими словами)", key=key, height=140)
    st.info("Эту задачу программа не проверяет: решите на бумаге и сверьтесь с ключом после варианта.")
    return None


def ex_essay(item, key):
    show_text(item["q"])
    return st.text_area("Напишите эссе", key=key, height=260)


# ---- оценивание: возвращает (баллы от 0 до 1 или None, ваш ответ, правильный ответ)
def grade_exam_item(kind, item, ans):
    if kind == "tests":
        mine = "; ".join(t for l, t in item["opts"] if l in (ans or set())) or "—"
        right = "; ".join(t for l, t in item["opts"] if l in item["correct"])
        return (1.0 if (ans or set()) == set(item["correct"]) else 0.0), mine, right
    if kind == "defs":
        ok = check_short(ans or "", answer_variants(item["a"]))
        return (1.0 if ok else 0.0), (ans or "—"), item["a"].split("\n")[0]
    if kind == "match":
        t = item["type"]
        if t == "sequence":
            order = list(item["order"])
            picks = ans or []
            good = sum(1 for p, o in zip(picks, order) if p == o)
            right = " → ".join(item["items"][k] for k in order)
            mine = " → ".join(item["items"][p] if p is not None else "—" for p in picks) or "—"
            return good / len(order), mine, right
        if t == "choice":
            right = item["options"][item["correct"]]
            mine = item["options"][ans] if ans is not None else "—"
            return (1.0 if ans == item["correct"] else 0.0), mine, right
        given = ans or {}
        total = len(item["rows"]) * len(item["fill_headers"])
        good = sum(1 for (ri, ci), v in given.items() if v == item["answers"][ri][ci])
        right = "; ".join(" — ".join(r)[:60] + " → " + " | ".join(a) for r, a in zip(item["rows"], item["answers"]))
        return good / max(1, total), "верно %d из %d" % (good, total), right
    if kind == "tasks":
        mode = task_mode(item)
        right = clean_markers(item["answer"])
        if mode == "manual":
            return None, "—", right
        if mode == "numeric":
            ok, _ = check_numeric(ans or "", expected_numbers(item["answer"]))
            return (1.0 if ok else 0.0), (ans or "—"), right
        if mode == "short":
            ok = check_short(ans or "", item.get("accept") or answer_variants(right))
            return (1.0 if ok else 0.0), (ans or "—"), right
        ref = right + " " + " ".join(clean_markers(b.get("t", "")) for b in item["solution"] if b["k"] == "p")
        res = check_text(ans or "", ref, " ".join(b.get("t", "") for b in item["cond"] if b["k"] == "p"))
        return min(1.0, res["coverage"] / 0.5), (ans or "—"), right
    txt = ans or ""
    if len(txt.split()) < 5:
        return 0.0, txt or "—", "(см. примерный ответ)"
    res = check_text(txt, item["a"], item["q"], item.get("idf"))
    return min(1.0, res["coverage"] / 0.7), txt, "Не хватает понятий: " + (", ".join(res["missing"]) or "—")


def play_exam():
    ex = st.session_state["exam"]
    if ex["result"]:
        show_exam_result(ex)
        return
    st.subheader("📋 Вариант")
    lim = " Лимит по времени: %d мин." % ex["limit"] if ex["limit"] else ""
    st.caption("Решай всё подряд, ответы проверятся в самом конце.%s Время идёт с момента запуска варианта." % lim)
    with st.form("exam_%s" % ex["id"]):
        answers = {}
        for si, sec in enumerate(ex["sections"]):
            st.header(sec["title"])
            for n, item in enumerate(sec["items"]):
                key = "ex%s_%d_%d" % (ex["id"], si, n)
                st.markdown("**%d.**" % (n + 1))
                if sec["kind"] == "tests":
                    answers[(si, n)] = ex_test(item, key)
                elif sec["kind"] == "defs":
                    answers[(si, n)] = ex_defs(item, key)
                elif sec["kind"] == "match":
                    answers[(si, n)] = ex_match(item, key, ex["id"] + si * 100 + n)
                elif sec["kind"] == "tasks":
                    answers[(si, n)] = ex_task(item, key)
                else:
                    answers[(si, n)] = ex_essay(item, key)
                st.divider()
        sub = st.form_submit_button("✅ Завершить и проверить", type="primary")
    if sub:
        elapsed = time.time() - ex["start"]
        out = []
        for si, sec in enumerate(ex["sections"]):
            rows = []
            for n, item in enumerate(sec["items"]):
                sc, mine, right = grade_exam_item(sec["kind"], item, answers.get((si, n)))
                q = item.get("q") or item.get("prompt") or "Задача (%s)" % item.get("source", "")
                rows.append({"score": sc, "mine": mine, "right": right, "q": q})
            out.append({"title": sec["title"], "rows": rows})
        ex["result"] = {"sections": out, "elapsed": elapsed}
        st.rerun()


def show_exam_result(ex):
    res = ex["result"]
    got = tot = 0.0
    st.header("Результат варианта")
    table = ["| Часть | Баллы | % |", "|---|---|---|"]
    for sec in res["sections"]:
        g = [r["score"] for r in sec["rows"] if r["score"] is not None]
        a, b = sum(g), len(g)
        got += a
        tot += b
        table.append("| %s | %.1f из %d | %d%% |" % (sec["title"], a, b, int(round(100 * a / b)) if b else 0))
    st.markdown("\n".join(table))
    pct = int(round(100 * got / tot)) if tot else 0
    mins = int(res["elapsed"] // 60)
    st.metric("Итого", "%.1f из %d (%d%%)" % (got, tot, pct))
    msg = "Времени ушло: %d мин." % mins
    if ex["limit"]:
        msg += " Лимит был %d мин - %s." % (ex["limit"], "уложилась" if mins <= ex["limit"] else "не уложилась")
    st.caption(msg)
    if any(r["score"] is None for sec in res["sections"] for r in sec["rows"]):
        st.caption("Задачи без автопроверки в баллы не входят - сверь их с ключом сама.")
    st.subheader("Разбор")
    for sec in res["sections"]:
        bad = [r for r in sec["rows"] if r["score"] is None or r["score"] < 1.0]
        with st.expander("%s: разобрать %d из %d" % (sec["title"], len(bad), len(sec["rows"])), expanded=False):
            if not bad:
                st.success("Всё верно!")
            for r in bad:
                st.markdown("**%s**" % html.escape(clean_markers(r["q"])[:350]), unsafe_allow_html=True)
                st.markdown("Твой ответ: %s" % html.escape(str(r["mine"])[:600]))
                st.markdown("Правильно: %s" % html.escape(str(r["right"])[:900]))
                st.divider()
    c1, c2 = st.columns(2)
    if c1.button("🔀 Новый вариант (с теми же настройками)", type="primary"):
        files = find_files()
        st.session_state["exam"] = build_exam(files, ex["counts"], ex["limit"])
        st.rerun()
    if c2.button("Закрыть"):
        st.session_state.pop("exam", None)
        st.session_state["view"] = None
        st.rerun()


# ---------------------------------------------------------------- итоги
def show_summary(run, files):
    items, res = run["items"], run["res"]
    graded = [k for k, v in res.items() if v.get("ok") is not None]
    good = sum(1 for k in graded if res[k]["ok"])
    st.balloons() if graded and good == len(items) else None
    st.header("Итоги: %d из %d" % (good, len(items)))
    wrong = [k for k in range(len(items)) if not res.get(k, {}).get("ok")]
    if wrong:
        st.write("Нужно повторить: %d" % len(wrong))
        if st.button("🔁 Повторить только ошибки", type="primary"):
            sub = []
            for k in wrong:
                it = dict(items[k])
                if run["kind"] == "tests":
                    it["perm"] = random.sample(range(len(it["opts"])), len(it["opts"]))
                sub.append(it)
            random.shuffle(sub)
            new_run(run["kind"], run["title"] + " (ошибки)", sub)
            st.rerun()
        with st.expander("Показать, где были ошибки"):
            for k in wrong:
                it = items[k]
                if run["kind"] == "tests":
                    right = "; ".join(t for l, t in it["opts"] if l in it["correct"])
                    st.markdown("**%s**<br>Правильно: %s" % (html.escape(it["q"]), html.escape(right)), unsafe_allow_html=True)
                elif run["kind"] in ("defs", "essay"):
                    st.markdown("**%s**<br>Ключ: %s" % (html.escape(it["q"][:300]), html.escape(it["a"][:400])), unsafe_allow_html=True)
                elif run["kind"] == "tasks":
                    st.markdown("**Задача (%s)**: ответ - %s" % (it.get("source", ""), clean_markers(it["answer"])[:300]))
                else:
                    st.markdown("**%s**" % html.escape(it["prompt"][:200]))
                st.divider()
    else:
        st.success("Ошибок нет - отлично! 🎉")
    if st.button("🔀 Начать заново (всё перемешать)"):
        items2 = build_items(run["kind"], files, run.get("sel", "ALL"), run.get("limit", 0), run.get("dedup", True))
        new_run(run["kind"], run["title"].replace(" (ошибки)", ""), items2)
        st.session_state["run"]["sel"] = run.get("sel", "ALL")
        st.session_state["run"]["limit"] = run.get("limit", 0)
        st.session_state["run"]["dedup"] = run.get("dedup", True)
        st.rerun()


# =====================================================================
#  ГЛАВНАЯ СТРАНИЦА
# =====================================================================
MODES = {
    "📝 Тесты": "tests",
    "🔤 Определения": "defs",
    "🔗 Соотнесение": "match",
    "🧮 Задачи": "tasks",
    "✍️ Эссе": "essay",
    "📋 Вариант (как на проверочной)": "exam",
}
PLAYERS = {"tests": play_test, "defs": play_defs, "match": play_match, "tasks": play_task, "essay": play_essay}


def main():
    st.set_page_config(page_title="Тренажёр к диагностической работе", page_icon="📝", layout="wide")
    st.title("📝 Тренажёр к диагностической работе")
    files = find_files()

    with st.sidebar:
        st.header("Что решаем?")
        mode_label = st.radio("Вид заданий", list(MODES.keys()))
        kind = MODES[mode_label]
        sel = "ALL"
        if kind == "tests":
            if not files["tests"]:
                st.warning("Не найдено ни одного .txt с тестами.")
            else:
                names = {"ALL": "Все темы вперемешку"}
                for p in files["tests"]:
                    names[p] = os.path.splitext(os.path.basename(p))[0]
                sel = st.selectbox("Тема", list(names.keys()), format_func=lambda k: names[k])
        need = {"defs": "defs", "tasks": "tasks", "match": "matching", "essay": "essays"}.get(kind)
        counts, limit_min = {}, 0
        if kind == "exam":
            st.caption("Сколько заданий каждого вида взять в вариант (0 = не брать):")
            counts["tests"] = st.number_input("Тесты", min_value=0, value=20, step=5)
            counts["defs"] = st.number_input("Определения", min_value=0, value=5, step=1)
            counts["match"] = st.number_input("Соотнесение", min_value=0, value=2, step=1)
            counts["tasks"] = st.number_input("Задачи", min_value=0, value=3, step=1)
            counts["essay"] = st.number_input("Эссе", min_value=0, value=1, step=1)
            limit_min = st.number_input("Лимит времени, мин (0 = без лимита)", min_value=0, value=90, step=10)
            limit = 0
            dedup = True
        else:
            if need and not files[need]:
                st.warning("Не найден файл с данными для этого раздела (см. инструкцию).")
            limit = st.number_input("Сколько заданий взять (0 = все)", min_value=0, value=0, step=5)
            dedup = True
            if kind in ("tests", "defs"):
                dedup = st.checkbox("Убрать повторяющиеся вопросы", value=True)
        start = st.button("▶ Начать / перемешать заново", type="primary")

    if start:
        if kind == "exam":
            ex = build_exam(files, counts, limit_min)
            if not ex["sections"]:
                st.error("Нечего собирать: проверь, что файлы с данными лежат в репозитории.")
            else:
                st.session_state["exam"] = ex
                st.session_state["view"] = "exam"
                st.rerun()
        elif kind == "tests" and not files["tests"] or (need and not files[need]):
            st.error("Для этого раздела нет файлов с данными.")
        else:
            items = build_items(kind, files, sel, int(limit), dedup)
            if not items:
                st.error("Не удалось загрузить задания. Проверьте файлы.")
            else:
                title = mode_label if kind != "tests" else "Тесты: %s" % ("все темы" if sel == "ALL" else os.path.splitext(os.path.basename(sel))[0])
                new_run(kind, title, items)
                st.session_state["run"].update({"sel": sel, "limit": int(limit), "dedup": dedup})
                st.session_state["view"] = "run"
                st.rerun()

    if st.session_state.get("view") == "exam" and st.session_state.get("exam"):
        play_exam()
        return

    run = st.session_state.get("run")
    if not run:
        st.info("Выберите вид заданий слева и нажмите «▶ Начать». Каждый запуск перемешивает задания (в тестах - и варианты ответов).")
        return
    st.subheader(run["title"])
    n = len(run["items"])
    i = run["i"]
    if i >= n:
        show_summary(run, files)
        return
    st.progress(i / n, text="Задание %d из %d" % (i + 1, n))
    PLAYERS[run["kind"]](run, i, run["items"][i])


if __name__ == "__main__":
    main()
