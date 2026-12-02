#!/usr/bin/env python3
"""
TikTok warm-up v3: контекстный анализ комментариев + многоэтапный обход (Termux + Shizuku/ADB).
Запуск:  python tiktok_phone_app.py   ->   http://127.0.0.1:8080
Только стандартная библиотека Python.
"""
import base64
import json
import random
import re
import shlex
import shutil
import subprocess
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CFG_FILE, ST_FILE = Path("config.json"), Path("state.json")

DEFAULT = {
    "queries": [
        "прогрев аккаунта",
        "продвижение в тикток",
        "алгоритмы тикток",
    ],
    "package": "com.zhiliaoapp.musically",
    "limits": {
        "follow": 18,
        "like": 35,
        "comment": 7,
        "repost": 6,
        "copy_link": 14,
        "reply": 7,
    },
    "comment_buckets": {
        "question": [
            "А это нормально работает на новых акках без прогрева?",
            "Подскажи, сколько дней обычно держишь такой темп?",
            "На свежих аккаунтах это сразу даёт результат или лучше потише?",
        ],
        "positive": [
            "Очень по делу, забрал себе 👍",
            "Хороший разбор, без воды",
            "Толково объяснил, спасибо!",
            "Реально полезно, буду пробовать",
        ],
        "skeptic_or_debate": [
            "Спорный момент, у меня на других нишах работало иначе",
            "Интересно, но всё сильно зависит от самого контента",
            "Не всегда так гладко, но логика понятна",
        ],
        "general": [
            "Интересный подход, возьму на заметку",
            "Полезная тема, жду продолжения",
            "В целом согласен с мыслью",
        ],
    },
    "reply_buckets": {
        "question": [
            "Обычно да, если не жестить с действиями в первые дни.",
            "Я смотрю по охватам первые пару дней и дальше корректирую.",
            "Лучше плавно, чтобы не словить лишних ограничений.",
        ],
        "positive": [
            "Согласен, по делу написано 👍",
            "Тоже так думаю, подход рабочий",
            "Полностью поддерживаю!",
        ],
        "skeptic_or_debate": [
            "Да, от ниши и подачи реально многое зависит",
            "Есть такое, но в базе мысль здравая",
            "Согласен, единого шаблона тут нет",
        ],
        "general": [
            "Хороший коммент, согласен",
            "По делу 🙌",
            "Да, тоже так считаю",
        ],
    },
    "watch_min": 7,
    "watch_max": 18,
    "pause_min": 6,
    "pause_max": 16,
    "videos_per_run": 35,
    "warmup_gentle_videos": 6,
    "action_chance": 0.72,
    "reply_chance": 0.60,
    "comment_chance": 0.65,
}

L = {
    "follow": r"^(Подписаться|Follow)$",
    "users_tab": r"^(Аккаунты|Users|Accounts)$",
    "videos_tab": r"^(Видео|Videos)$",
    "share": r"(Поделиться|Share|Поделиться видео|Share video)",
    "copy": r"(Копировать ссылку|Copy link|Copy)",
    "repost": r"^(Репост|Repost)$",
    "comments": r"(\d+\s*)?(комментар\w*|comment\w*)",
    "box": r"(Добавить комментарий|Add comment|Оставьте комментарий|Leave a comment)",
    "send": r"^(Отправить|Send|Post|Опубликовать)$",
    "reply": r"^(Ответить|Reply)$",
}

UI_NOISE = re.compile(
    r"^(\d+([.,]\d+)?[KMB тыс. млн.]*|"
    r"Подписаться|Follow|Подписки|Following|Ответить|Reply|"
    r"Добавить комментарий|Add comment|Оставьте комментарий|Leave a comment|"
    r"Поделиться|Share|Репост|Repost|Создатель|Creator|Автор|Author)$",
    re.I,
)

cfg = json.loads(CFG_FILE.read_text("utf-8")) if CFG_FILE.exists() else json.loads(json.dumps(DEFAULT))
for k, v in DEFAULT.items():
    if k not in cfg:
        cfg[k] = json.loads(json.dumps(v))
    elif isinstance(v, dict):
        for sk, sv in v.items():
            if isinstance(sv, dict):
                cfg[k].setdefault(sk, json.loads(json.dumps(sv)))
                for ssk, ssv in sv.items():
                                    cfg[k][sk].setdefault(ssk, ssv)
                            else:
                                cfg[k].setdefault(sk, sv)

                LOG, STOP, RUN = [], threading.Event(), {"on": False}
                STATE_LOCK = threading.Lock()


                def new_state():
                    return {"date": str(date.today()), "count": {k: 0 for k in DEFAULT["limits"]}}


                def load_state():
                    st = new_state()
                    if ST_FILE.exists():
                        try:
                            s = json.loads(ST_FILE.read_text("utf-8"))
                            if s.get("date") == str(date.today()):
                                for k in st["count"]:
                                    st["count"][k] = int(s.get("count", {}).get(k, 0))
                        except Exception:
                            pass
                    return st


                state = load_state()


                def log(m):
                    line = time.strftime("%H:%M:%S ") + str(m)
                    print(line)
                    with STATE_LOCK:
                        LOG.append(line)
                        del LOG[:-250]


                class Stop(Exception):
                    pass


                def nap(a, b):
                    lo, hi = max(0.2, float(a)), max(float(a) + 0.2, float(b))
                    if STOP.wait(random.uniform(lo, hi)):
                        raise Stop()


                # ---------- ADB / Shizuku ----------
                def adb(*a, timeout=40):
                    return subprocess.run(["adb", *a], capture_output=True, text=True, timeout=timeout).stdout


                USE_RISH = shutil.which("rish") is not None


                def sh(cmd):
                    if USE_RISH:
                        return subprocess.run(["rish", "-c", cmd], capture_output=True, text=True, timeout=40).stdout
                    return adb("shell", cmd)


                def screen():
                    out = sh("wm size")
                    m = re.search(r"(\d+)x(\d+)", out)
                    if not m:
                        return 1080, 2400
                    return int(m[1]), int(m[2])


                def ui():
                    for _ in range(3):
                        if STOP.is_set():
                            raise Stop()
                        sh("uiautomator dump /sdcard/ui.xml >/dev/null 2>&1")
                        x = sh("cat /sdcard/ui.xml 2>/dev/null")
                        idx = x.find("<")
                        if idx == -1:
                            nap(0.6, 1.2)
                            continue
                        try:
                            root = ET.fromstring(x[idx:])
                        except Exception:
                            nap(0.6, 1.2)
                            continue
                        out = []
                        for n in root.iter("node"):
                            m = re.findall(r"\d+", n.get("bounds", ""))
                            if len(m) == 4:
                                a, b, c, d = map(int, m)
                                if c > a and d > b:
                                    out.append({
                                        "t": (n.get("text", "") or "").strip(),
                                        "d": (n.get("content-desc", "") or "").strip(),
                                        "x": (a + c) // 2,
                                        "y": (b + d) // 2,
                                        "top": b,
                                        "bottom": d,
                                        "clickable": n.get("clickable") == "true",
                                    })
                        return out
                    return []


                def find(pat, nodes=None):
                    src = nodes if nodes is not None else ui()
                    return [n for n in src if re.search(pat, n["t"], re.I) or re.search(pat, n["d"], re.I)]


                def tap(n):
                    sh(f"input tap {n['x']} {n['y']}")


                def back():
                    sh("input keyevent 4")


                def swipe_up(w, h, short=False, slow=False):
                    y1, y2 = (0.72, 0.36) if short else (0.82, 0.24)
                    dur = random.randint(480, 760) if slow else random.randint(260, 460)
                    x = w // 2 + random.randint(-30, 30)
                    sh(f"input swipe {x} {int(h * y1)} {x} {int(h * y2)} {dur}")


                def swipe_down(w, h, short=True):
                    y1, y2 = (0.35, 0.72) if short else (0.28, 0.78)
                    x = w // 2 + random.randint(-25, 25)
                    sh(f"input swipe {x} {int(h * y1)} {x} {int(h * y2)} {random.randint(300, 480)}")


                def type_text(t):
                    b = base64.b64encode(t.encode("utf-8")).decode("ascii")
                    sh(f"am broadcast -a ADB_INPUT_B64 --es msg {shlex.quote(b)} >/dev/null 2>&1")
                    nap(0.8, 1.6)


                def setup_ime():
                    ime_list = sh("ime list -s")
                    if "adbkeyboard" in ime_list.lower():
                        sh("ime enable com.android.adbkeyboard/.AdbIME >/dev/null 2>&1")
                        sh("ime set com.android.adbkeyboard/.AdbIME >/dev/null 2>&1")
                        return True
                    log("ADBKeyboard не найден: ввод текста (комментарии/ответы) может не сработать.")
                    return False


                # ---------- Лимиты и запросы ----------
                def sync_day():
                    today = str(date.today())
                        with STATE_LOCK:
                            if state.get("date") != today:
                                state["date"] = today
                                state["count"] = {k: 0 for k in DEFAULT["limits"]}
                                ST_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), "utf-8")


                    def can(a):
                        sync_day()
                        with STATE_LOCK:
                            return state["count"].get(a, 0) < cfg["limits"].get(a, 0)


                    def done(a):
                        sync_day()
                        with STATE_LOCK:
                            state["count"][a] = state["count"].get(a, 0) + 1
                            cur = state["count"][a]
                            lim = cfg["limits"].get(a, 0)
                            ST_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), "utf-8")
                        log(f"[{a}] {cur}/{lim}")
                        nap(cfg["pause_min"], cfg["pause_max"])


                    def get_queries():
                        qs = [q.strip() for q in cfg.get("queries", []) if str(q).strip()]
                        return qs or ["прогрев аккаунта"]


                    # ---------- Анализ комментариев ----------
                    def classify_text(txt):
                        s = txt.lower()
                        if "?" in s or re.search(
                            r"\b(как|сколько|зачем|почему|где|когда|можно ли|работает ли|подскажи|подскажите|посоветуй|кто|что за)\b",
                            s,
                        ):
                            return "question"
                        if re.search(
                            r"\b(не согласен|спорн\w*|бред|скам|развод|не работает|чушь|сомнева\w*|вряд ли|миф)\b",
                            s,
                        ):
                            return "skeptic_or_debate"
                        if re.search(
                            r"\b(топ|круто|годно|полезн\w*|спасибо|благодар\w*|красав\w*|респект|лайк|огонь|супер|класс|взял на заметку)\b",
                            s,
                        ) or "👍" in s or "🔥" in s or "❤" in s:
                            return "positive"
                        return "general"


                    def extract_comment_candidates(nodes):
                        """Ищет текстовые блоки комментариев и ближайшие к ним кнопки 'Ответить'."""
                        reply_btns = [n for n in nodes if re.search(L["reply"], n["t"], re.I) or re.search(L["reply"], n["d"], re.I)]
                        text_nodes = []
                        for n in nodes:
                            t = n["t"]
                            if not t or len(t) < 4:
                                continue
                            if UI_NOISE.match(t):
                                continue
                            # Отбрасываем ники без пробелов/знаков, если они слишком короткие или похожи на @handle
                            if t.startswith("@") and " " not in t:
                                continue
                            if len(t) <= 18 and " " not in t and not re.search(r"[?!.…]", t):
                                continue
                            text_nodes.append(n)

                        pairs = []
                        for tn in text_nodes:
                            best_btn = None
                            best_dist = 999999
                            for rb in reply_btns:
                                # Кнопка "Ответить" обычно на той же строке или чуть ниже комментария
                                dy = rb["y"] - tn["y"]
                                if -35 <= dy <= 130:
                                    dist = abs(dy) + abs(rb["x"] - tn["x"]) * 0.15
                                    if dist < best_dist:
                                        best_dist = dist
                                        best_btn = rb
                            pairs.append({
                                "text": tn["t"],
                                "bucket": classify_text(tn["t"]),
                                "reply_btn": best_btn,
                                "y": tn["y"],
                            })
                        return pairs


                    def analyze_thread_mood(nodes):
                        pairs = extract_comment_candidates(nodes)
                        if not pairs:
                            return "general", []
                        counts = {}
                        for p in pairs:
                            counts[p["bucket"]] = counts.get(p["bucket"], 0) + 1
                        dominant = max(counts.items(), key=lambda kv: kv[1])[0]
                        return dominant, pairs


                    def pick_from_buckets(bucket_map, bucket_name):
                        pool = bucket_map.get(bucket_name) or bucket_map.get("general") or []
                        if not pool:
                            for v in bucket_map.values():
                                if v:
                                    pool = v
                                    break
                        return random.choice(pool) if pool else None


                    # ---------- Этапы обхода ----------
                    def open_search(kind, query):
                        url = f"https://www.tiktok.com/search/{kind}?q=" + urllib.parse.quote(query)
                        sh(f"am start -a android.intent.action.VIEW -d {shlex.quote(url)} -p {shlex.quote(cfg['package'])} >/dev/null 2>&1")
                        nap(6, 9)


                    def stage_follow(w, h, query):
                        log(f"Этап подписок по запросу: «{query}»")
                        open_search("user", query)
                        tabs = find(L["users_tab"])
                        if tabs:
                            tap(tabs[0])
                            nap(2, 3.5)

                        seen_coords = set()
                        stagnant_swipes = 0
                        for _ in range(15):
                                if STOP.is_set():
                                    raise Stop()
                                if not can("follow"):
                                    break
                                nodes = ui()
                                btns = find(L["follow"], nodes)
                                btns.sort(key=lambda n: n["y"])
                                clicked_any = False
                                for n in btns:
                                    if not can("follow"):
                                        break
                                    key = (n["x"] // 25, n["y"] // 25)
                                    if key in seen_coords:
                                        continue
                                    seen_coords.add(key)
                                    tap(n)
                                    clicked_any = True
                                    done("follow")
                                if clicked_any:
                                    stagnant_swipes = 0
                                else:
                                    stagnant_swipes += 1
                                    if stagnant_swipes >= 3:
                                        log("Новых кнопок подписки не найдено — переходим к следующему этапу.")
                                        break
                                swipe_up(w, h, short=True, slow=True)
                                nap(2.5, 4.5)


                        def send_input():
                            s = find(L["send"])
                            if s:
                                tap(s[0])
                            else:
                                sh("input keyevent 66")
                            nap(1.2, 2.2)


                        def like_video(w, h):
                            if not can("like"):
                                return
                            cx = w // 2 + random.randint(-25, 25)
                            cy = h // 2 + random.randint(-35, 35)
                            sh(f"input tap {cx} {cy}; sleep 0.13; input tap {cx} {cy}")
                            done("like")


                        def share_action(key, pat):
                            def run_share(w, h):
                                if not can(key):
                                    return
                                nodes = ui()
                                s = find(L["share"], nodes)
                                if not s:
                                    return
                                tap(s[0])
                                nap(1.8, 3.0)
                                for attempt in range(3):
                                    target = find(pat)
                                    if target:
                                        tap(target[0])
                                        done(key)
                                        return
                                    if attempt < 2:
                                        sh(f"input swipe {int(w * 0.8)} {int(h * 0.78)} {int(w * 0.2)} {int(h * 0.78)} 300")
                                        nap(1.0, 1.8)
                                back()
                                nap(0.8, 1.5)
                            return run_share


                        def close_keyboard_if_open():
                            if "mInputShown=true" in sh("dumpsys input_method"):
                                back()
                                nap(0.6, 1.2)


                        def comments_and_replies(w, h):
                            if not (can("comment") or can("reply")):
                                return
                            c = find(L["comments"])
                            if not c:
                                return
                            tap(c[0])
                            nap(2.2, 3.6)

                            try:
                                nodes = ui()
                                mood, pairs = analyze_thread_mood(nodes)
                                if not pairs:
                                    # Пробуем чуть пролистать вниз, чтобы прогрузились комментарии
                                    swipe_up(w, h, short=True, slow=True)
                                    nap(1.5, 2.5)
                                    nodes = ui()
                                    mood, pairs = analyze_thread_mood(nodes)

                                if pairs:
                                    log(f"Анализ комментов ({len(pairs)} шт.): преобладает тон «{mood}»")
                                else:
                                    log("Комментариев на экране не распознано — используем общий тон.")

                                # 1. Контекстный ответ на конкретный комментарий
                                if can("reply") and random.random() < cfg["reply_chance"]:
                                    replied = False
                                    for _ in range(3):
                                        cur_nodes = ui()
                                        _, cur_pairs = analyze_thread_mood(cur_nodes)
                                        with_btn = [p for p in cur_pairs if p["reply_btn"] is not None]
                                        if with_btn:
                                            target = random.choice(with_btn)
                                            txt = pick_from_buckets(cfg["reply_buckets"], target["bucket"])
                                            if txt:
                                                log(f"Ответ на [{target['bucket']}] «{target['text'][:35]}...» -> «{txt}»")
                                                tap(target["reply_btn"])
                                                nap(1.0, 2.0)
                                                type_text(txt)
                                                send_input()
                                                close_keyboard_if_open()
                                                done("reply")
                                                replied = True
                                                break
                                        swipe_up(w, h, short=True, slow=True)
                                        nap(1.5, 2.5)
                                    if not replied:
                                        log("Подходящая кнопка 'Ответить' не найдена.")

                                # 2. Контекстный комментарий под видео с учётом тона обсуждения
                                if can("comment") and random.random() < cfg["comment_chance"]:
                                    boxes = find(L["box"])
                                                if not boxes:
                                                    swipe_down(w, h, short=True)
                                                    nap(1.0, 1.6)
                                                    boxes = find(L["box"])
                                                if boxes:
                                                    txt = pick_from_buckets(cfg["comment_buckets"], mood)
                                                    if txt:
                                                        log(f"Комментарий [{mood}] -> «{txt}»")
                                                        tap(boxes[0])
                                                        nap(1.0, 2.0)
                                                        type_text(txt)
                                                        send_input()
                                                        close_keyboard_if_open()
                                                        done("comment")
                                        finally:
                                            close_keyboard_if_open()
                                            back()
                                            nap(1.0, 1.8)


                                    def stage_videos(w, h, query):
                                        log(f"Этап видео по запросу: «{query}»")
                                        open_search("video", query)
                                        tabs = find(L["videos_tab"])
                                        if tabs:
                                            tap(tabs[0])
                                            nap(2, 3)

                                        # Небольшой случайный сдвиг точки клика по первому видео сетки
                                        col_x = random.choice([0.27, 0.72])
                                        row_y = random.choice([0.40, 0.46])
                                        sh(f"input tap {int(w * col_x)} {int(h * row_y)}")
                                        nap(4, 6)

                                        gentle_n = max(0, int(cfg.get("warmup_gentle_videos", 5)))
                                        active_actions = [
                                            lambda w, h: like_video(w, h),
                                            share_action("copy_link", L["copy"]),
                                            share_action("repost", L["repost"]),
                                            comments_and_replies,
                                        ]

                                        for i in range(cfg["videos_per_run"]):
                                            if STOP.is_set():
                                                raise Stop()
                                            if all(not can(k) for k in ("like", "comment", "repost", "copy_link", "reply")):
                                                log("Все дневные лимиты по активности достигнуты.")
                                                break

                                            # Первые видео — мягкий просмотр (только редкий лайк), затем полная активность
                                            is_gentle = i < gentle_n
                                            watch_lo = cfg["watch_min"] + (2 if is_gentle else 0)
                                            watch_hi = cfg["watch_max"] + (5 if is_gentle else 0)
                                            nap(watch_lo, watch_hi)

                                            if is_gentle:
                                                if can("like") and random.random() < 0.25:
                                                    like_video(w, h)
                                            else:
                                                chosen = active_actions[:]
                                                random.shuffle(chosen)
                                                for act in chosen:
                                                    if STOP.is_set():
                                                        raise Stop()
                                                    if random.random() < cfg["action_chance"]:
                                                        act(w, h)

                                            # Иногда делаем короткий откат назад по ленте, как живой пользователь
                                            if i > 2 and random.random() < 0.12:
                                                log("Короткий скролл назад по ленте...")
                                                swipe_down(w, h, short=True)
                                                nap(3, 6)

                                            swipe_up(w, h)
                                            nap(1.5, 3.2)

                                            if (i + 1) % 6 == 0:
                                                log("Пауза для естественного ритма...")
                                                nap(35, 100)


                                    def worker():
                                        RUN["on"] = True
                                        STOP.clear()
                                        try:
                                            if USE_RISH:
                                                if "ok" not in sh("echo ok"):
                                                    log("Shizuku не запущен. Откройте Shizuku и нажмите Start.")
                                                    return
                                            elif "\tdevice" not in adb("devices"):
                                                log("ADB не подключён. Настройте ADB или используйте Shizuku.")
                                                return

                                            setup_ime()
                                            w, h = screen()
                                            log(f"Экран: {w}x{h} | Режим: {'Shizuku (rish)' if USE_RISH else 'ADB'}")
                                            sh(f"monkey -p {shlex.quote(cfg['package'])} -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1")
                                            nap(5, 7)

                                            queries = get_queries()
                                            random.shuffle(queries)

                                            for idx, q in enumerate(queries):
                                                if STOP.is_set():
                                                    raise Stop()
                                                log(f"--- Запрос {idx + 1}/{len(queries)}: «{q}» ---")
                                                if can("follow"):
                                                    stage_follow(w, h, q)
                                                stage_videos(w, h, q)
                                                if all(not can(k) for k in ("follow", "like", "comment", "repost", "copy_link", "reply")):
                                                    break
                                                if idx + 1 < len(queries):
                                                    log("Перерыв между поисковыми циклами...")
                                                    nap(25, 65)

                                            log("Обход завершён. Счётчики: " + json.dumps(state["count"], ensure_ascii=False))
                                        except Stop:
                                            log("Остановлено пользователем.")
                                            except Exception as e:
                                                    log(f"Ошибка выполнения: {e}")
                                                finally:
                                                    RUN["on"] = False


                                            # ---------- Веб-панель ----------
                                            PAGE = r"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
                                            <meta name="viewport" content="width=device-width,initial-scale=1"><title>TikTok Warm-up v3</title>
                                            <style>
                                            body{font:15px system-ui,-apple-system,sans-serif;background:#0f1115;color:#f1f5f9;margin:0;padding:14px;max-width:640px;margin:auto}
                                            h1{font-size:20px;margin:6px 0 12px}
                                            button{padding:11px 15px;border:0;border-radius:10px;font-size:14px;font-weight:600;margin:4px 4px 4px 0;cursor:pointer}
                                            .go{background:#22c55e;color:#052e16}.no{background:#ef4444;color:#fff}.sv{background:#3b82f6;color:#fff}.rs{background:#334155;color:#f8fafc}
                                            input,textarea{width:100%;box-sizing:border-box;background:#181c24;color:#f1f5f9;border:1px solid #2e3646;border-radius:8px;padding:8px 10px;margin:4px 0 10px}
                                            label{display:block;font-size:13px;color:#94a3b8}
                                            pre{background:#07080a;color:#cbd5e1;padding:10px;border-radius:8px;height:230px;overflow:auto;font-size:12px;white-space:pre-wrap;border:1px solid #1e2430}
                                            #lim{display:grid;grid-template-columns:1fr 1fr;gap:0 12px}
                                            .c{background:#161a22;border:1px solid #232a38;border-radius:12px;padding:12px;margin:10px 0}
                                            .row{display:flex;gap:8px}
                                            h3{font-size:14px;margin:12px 0 4px;color:#e2e8f0}
                                            </style></head><body>
                                            <h1>TikTok Warm-up v3</h1>
                                            <div class="c">
                                              <b id="st">Загрузка...</b>
                                              <div id="cnt" style="margin:8px 0;color:#94a3b8;font-size:13px"></div>
                                              <button class="go" onclick="api('/api/start',{})">Старт</button>
                                              <button class="no" onclick="api('/api/stop',{})">Стоп</button>
                                              <button class="rs" onclick="resetCnt()">Сброс счётчика</button>
                                            </div>
                                            <div class="c">
                                              <label>Поисковые запросы (по одному на строку — будут чередоваться)</label>
                                              <textarea id="qs" rows="3"></textarea>
                                              <label>Пакет приложения TikTok</label><input id="pkg">
                                              <div class="row">
                                                <div style="flex:1"><label>Видео за запрос</label><input id="vids" type="number"></div>
                                                <div style="flex:1"><label>Мягкий просмотр (кол-во видео)</label><input id="gentle" type="number"></div>
                                              </div>
                                              <label>Время просмотра видео, сек (от / до)</label>
                                              <div class="row"><input id="wmin" type="number"><input id="wmax" type="number"></div>
                                              <label>Пауза после действий, сек (от / до)</label>
                                              <div class="row"><input id="pmin" type="number"><input id="pmax" type="number"></div>
                                              <label>Дневные лимиты</label><div id="lim"></div>

                                              <h3>Комментарии под видео по тону ветки (по 1 на строку)</h3>
                                              <label>Вопрос в ветке (question)</label><textarea id="cb_q" rows="2"></textarea>
                                              <label>Позитив / одобрение (positive)</label><textarea id="cb_p" rows="2"></textarea>
                                              <label>Спор / скепсис (skeptic_or_debate)</label><textarea id="cb_s" rows="2"></textarea>
                                              <label>Общий тон (general)</label><textarea id="cb_g" rows="2"></textarea>

                                              <h3>Ответы на конкретные комментарии (по 1 на строку)</h3>
                                              <label>Ответ на вопрос (question)</label><textarea id="rb_q" rows="2"></textarea>
                                              <label>Ответ на позитив (positive)</label><textarea id="rb_p" rows="2"></textarea>
                                              <label>Ответ на спор/скепсис (skeptic_or_debate)</label><textarea id="rb_s" rows="2"></textarea>
                                              <label>Общий ответ (general)</label><textarea id="rb_g" rows="2"></textarea>

                                              <button class="sv" onclick="save()">Сохранить настройки</button>
                                            </div>
                                            <div class="c"><b>Лог</b><pre id="log"></pre></div>
                                            <script>
                                            const $=i=>document.getElementById(i);let loaded=false;
                                            async function api(p,b){const r=await fetch(p,{method:b?'POST':'GET',headers:b?{'Content-Type':'application/json'}:undefined,body:b?JSON.stringify(b):undefined});return r.json()}
                                            const lines=t=>t.split('\n').map(s=>s.trim()).filter(Boolean);
                                            function fill(c){
                                              $('qs').value=(c.queries||[]).join('\n');
                                              $('pkg').value=c.package;$('vids').value=c.videos_per_run;$('gentle').value=c.warmup_gentle_videos||0;
                                              $('wmin').value=c.watch_min;$('wmax').value=c.watch_max;
                                              $('pmin').value=c.pause_min;$('pmax').value=c.pause_max;
                                                $('lim').innerHTML=Object.keys(c.limits).map(k=>`<div><label>${k}</label><input type=number data-k="${k}" value="${c.limits[k]}"></div>`).join('');
                                                const cb=c.comment_buckets||{};const rb=c.reply_buckets||{};
                                                $('cb_q').value=(cb.question||[]).join('\n');$('cb_p').value=(cb.positive||[]).join('\n');
                                                $('cb_s').value=(cb.skeptic_or_debate||[]).join('\n');$('cb_g').value=(cb.general||[]).join('\n');
                                                $('rb_q').value=(rb.question||[]).join('\n');$('rb_p').value=(rb.positive||[]).join('\n');
                                                $('rb_s').value=(rb.skeptic_or_debate||[]).join('\n');$('rb_g').value=(rb.general||[]).join('\n');
                                              }
                                              async function save(){
                                                const lim={};document.querySelectorAll('[data-k]').forEach(e=>lim[e.dataset.k]=+e.value);
                                                await api('/api/config',{
                                                  queries:lines($('qs').value),package:$('pkg').value.trim(),
                                                  videos_per_run:+$('vids').value,warmup_gentle_videos:+$('gentle').value,
                                                  watch_min:+$('wmin').value,watch_max:+$('wmax').value,
                                                  pause_min:+$('pmin').value,pause_max:+$('pmax').value,
                                                  limits:lim,
                                                  comment_buckets:{question:lines($('cb_q').value),positive:lines($('cb_p').value),skeptic_or_debate:lines($('cb_s').value),general:lines($('cb_g').value)},
                                                  reply_buckets:{question:lines($('rb_q').value),positive:lines($('rb_p').value),skeptic_or_debate:lines($('rb_s').value),general:lines($('cb_g').value)}
                                                });
                                                alert('Сохранено');
                                              }
                                              async function resetCnt(){await api('/api/reset',{});tick();}
                                              async function tick(){
                                                try{
                                                  const s=await api('/api/state');
                                                  if(!loaded){fill(s.cfg);loaded=true;}
                                                  $('st').textContent=s.running?'Статус: Работает':'Статус: Остановлен';
                                                  $('cnt').textContent=Object.entries(s.count).map(([k,v])=>`${k}: ${v}/${s.cfg.limits[k]}`).join(' · ');
                                                  const l=$('log');const atBottom=l.scrollTop+l.clientHeight>=l.scrollHeight-10;
                                                  l.textContent=s.log.join('\n');if(atBottom)l.scrollTop=l.scrollHeight;
                                                }catch(e){}
                                              }
                                              setInterval(tick,2000);tick();
                                              </script></body></html>"""


                                              class H(BaseHTTPRequestHandler):
                                                  def log_message(self, *a):
                                                      pass

                                                  def reply(self, body, ctype="application/json"):
                                                      b = body.encode("utf-8") if isinstance(body, str) else body
                                                      self.send_response(200)
                                                      self.send_header("Content-Type", ctype + "; charset=utf-8")
                                                      self.end_headers()
                                                      self.wfile.write(b)

                                                  def do_GET(self):
                                                      if self.path == "/api/state":
                                                          with STATE_LOCK:
                                                              payload = {
                                                                  "running": RUN["on"],
                                                                  "count": dict(state["count"]),
                                                                  "cfg": cfg,
                                                                  "log": list(LOG),
                                                              }
                                                          self.reply(json.dumps(payload, ensure_ascii=False))
                                                      else:
                                                          self.reply(PAGE, "text/html")

                                                  def do_POST(self):
                                                      length = int(self.headers.get("Content-Length", 0) or 0)
                                                      raw = self.rfile.read(length) if length > 0 else b"{}"
                                                      try:
                                                          data = json.loads(raw.decode("utf-8") or "{}")
                                                      except Exception:
                                                          data = {}

                                                      if self.path == "/api/start" and not RUN["on"]:
                                                          threading.Thread(target=worker, daemon=True).start()
                                                      elif self.path == "/api/stop":
                                                          STOP.set()
                                                      elif self.path == "/api/reset":
                                                          with STATE_LOCK:
                                                              state["date"] = str(date.today())
                                                              state["count"] = {k: 0 for k in DEFAULT["limits"]}
                                                              ST_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), "utf-8")
                                                          log("Дневные счётчики сброшены.")
                                                      elif self.path == "/api/config":
                                                          with STATE_LOCK:
                                                              for k in DEFAULT:
                                                                  if k in data:
                                                                      cfg[k] = data[k]
                                                              CFG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), "utf-8")
                                                          log("Настройки сохранены.")
                                                      self.reply("{}")


                                              if __name__ == "__main__":
                                                  print("Панель управления: http://127.0.0.1:8080")
                                                  ThreadingHTTPServer(("127.0.0.1", 8080), H).serve_forever()
