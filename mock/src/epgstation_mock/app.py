"""epgstation-tvの動作確認に使うEPGStation APIのモック。状態の変更はメモリー上だけに保持する。

ハンドラーはすべてasyncで、状態を読んでから変えるまでの間にawaitしないので、状態にロックは要らない。
"""

import json
import logging
import time
import tomllib
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, Response, StreamingResponse

from . import ts

ROOT = Path(__file__).parents[2]
API_DIR = ROOT / "data" / "api"
LOGO_DIR = ROOT / "data" / "logos"
TS_DIR = ROOT / "data" / "ts"
DAY_MS = 86400_000
JST_MS = 9 * 3600_000

log = logging.getLogger("uvicorn.error")
config = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))


def load(name):
    return json.loads((API_DIR / name).read_text(encoding="utf-8"))


def now_ms():
    return int(time.time() * 1000)


epgstation_config = load("config.json")
channels = load("channels.json")
channel_by_id = {c["id"]: c for c in channels}
schedules = load("schedules.json")
programs = [p for s in schedules for p in s["programs"]]
program_by_id = {p["id"]: p for p in programs}
recorded = load("recorded.json")["records"]
recording = load("recording.json")["records"]
reserves = load("reserves.json")["reserves"]
rules = load("rules.json")["rules"]


def shift_ms():
    days = config["shift_days"]
    if days != "auto":
        return days * DAY_MS
    first = min(p["startAt"] for p in programs)
    if first <= now_ms() < max(p["endAt"] for p in programs):
        return 0
    return (now_ms() - first) // DAY_MS * DAY_MS


SHIFT_MS = shift_ms()
for o in programs + recorded + recording + reserves:
    o["startAt"] += SHIFT_MS
    o["endAt"] += SHIFT_MS

PROGRAM_KEYS = (
    "startAt",
    "endAt",
    "name",
    "description",
    "extended",
    "rawExtended",
    "genre1",
    "subGenre1",
    "genre2",
    "subGenre2",
    "videoType",
    "videoResolution",
    "videoStreamContent",
    "videoComponentType",
    "audioSamplingRate",
)


def put_on_air():
    """録画中の録画とその予約を、同じ放送局で今放送中の番組に置き換える。どの日に起動しても録画中にする"""
    now = now_ms()
    for r in recording:
        p = next(
            (
                p
                for p in programs
                if p["channelId"] == r["channelId"] and p["startAt"] <= now < p["endAt"]
            ),
            None,
        )
        if not p:
            continue
        for o in [r] + [o for o in reserves if o.get("programId") == r["programId"]]:
            for k in PROGRAM_KEYS:
                o.pop(k, None)
            o.update({k: p[k] for k in PROGRAM_KEYS if k in p}, programId=p["id"])


put_on_air()


def default_ts(channel_id):
    channel_type = channel_by_id.get(channel_id, {}).get("channelType")
    return config["default_ts"].get(channel_type, config["default_ts"]["other"])


def live_ts(channel_id):
    return TS_DIR / config["live_ts"].get(str(channel_id), default_ts(channel_id))


# データのsizeは録画全体の大きさのまま残す。アプリは番組の長さとsizeを比べて、受信が欠けた録画を判定する
video_ts = {}  # ビデオファイルID → TS
for r in recorded + recording:
    path = TS_DIR / config["recorded_ts"].get(str(r["id"]), default_ts(r["channelId"]))
    for v in r.get("videoFiles", []):
        video_ts[v["id"]] = path

next_id = 1000


def new_id():
    global next_id
    next_id += 1
    return next_id


def reply(obj, status=200):
    return Response(
        json.dumps(obj, ensure_ascii=False, separators=(",", ":")),
        status,
        media_type="application/json; charset=utf-8",
    )


def not_found():
    return reply({"code": 404, "message": "not found"}, 404)


OK = {"code": 200}


async def body(request: Request):
    raw = await request.body()
    log.info("  body: %s", raw.decode("utf-8", "replace")[:500])
    return json.loads(raw) if raw else {}


def find(items, id):
    return next((i for i in items if i["id"] == id), None)


def time_reserve(channel_id, start_at, end_at, name, **extra):
    return {
        "id": new_id(),
        "isSkip": False,
        "isConflict": False,
        "isOverlap": False,
        "allowEndLack": True,
        "isTimeSpecified": True,
        "isDeleteOriginalAfterEncode": False,
        "channelId": channel_id,
        "channelType": channel_by_id[channel_id]["channelType"],
        "startAt": start_at,
        "endAt": end_at,
        "name": name,
        **extra,
    }


def program_reserve(p, **extra):
    r = {
        k: p.get(k)
        for k in (
            "channelId",
            "startAt",
            "endAt",
            "name",
            "description",
            "extended",
            "genre1",
            "subGenre1",
            "videoType",
            "videoResolution",
            "audioComponentType",
            "isFree",
        )
    }
    r.update(
        id=new_id(),
        isSkip=False,
        isConflict=False,
        isOverlap=False,
        allowEndLack=True,
        isTimeSpecified=False,
        isDeleteOriginalAfterEncode=False,
        channelType=channel_by_id[p["channelId"]]["channelType"],
        programId=p["id"],
    )
    r.update(extra)
    return r


def make_rule_reserves(rule):
    """キーワードのルールは一致した番組ごとに1件、時間指定のルールは各時間帯の次の回に1件の予約を作る"""
    search = rule["searchOption"]
    ids = search.get("channelIds") or []
    if not rule.get("isTimeSpecification"):
        keyword = search.get("keyword", "")
        reserves.extend(
            program_reserve(p, ruleId=rule["id"])
            for p in programs
            if (not ids or p["channelId"] in ids) and keyword in p["name"]
        )
        return
    if not ids or ids[0] not in channel_by_id:
        return
    now = now_ms()
    today = (now + JST_MS) // DAY_MS * DAY_MS - JST_MS
    for t in search.get("times", []):
        for d in range(8):
            start = today + d * DAY_MS + t["start"] * 1000
            weekday = time.gmtime((start + JST_MS) / 1000).tm_wday  # 月曜が0
            bit = 1 << ((weekday + 1) % 7)  # EPGStationは日曜が1、月曜が2…
            if start > now and t["week"] & bit:
                reserves.append(
                    time_reserve(
                        ids[0],
                        start,
                        start + t["range"] * 1000,
                        search.get("keyword", ""),
                        ruleId=rule["id"],
                    )
                )
                break


def remake_rule_reserves(rule):
    reserves[:] = [r for r in reserves if r.get("ruleId") != rule["id"]]
    if rule["reserveOption"].get("enable"):
        make_rule_reserves(rule)


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/api/config")
async def get_config():
    return reply(epgstation_config)


@app.get("/api/channels")
async def get_channels():
    return reply(channels)


@app.get("/api/channels/{id}/logo")
async def get_logo(id: int):
    path = LOGO_DIR / f"{id}.png"
    return FileResponse(path) if path.exists() else not_found()


@app.get("/api/schedules")
async def get_schedules(
    startAt: int,
    endAt: int,
    GR: bool = False,
    BS: bool = False,
    CS: bool = False,
    SKY: bool = False,
):
    types = {t for t, on in (("GR", GR), ("BS", BS), ("CS", CS), ("SKY", SKY)) if on}
    out = []
    for s in schedules:
        if s["channel"]["channelType"] in types:
            ps = [
                p
                for p in s["programs"]
                if p["endAt"] > startAt and p["startAt"] < endAt
            ]
            # EPGStationは番組の無いサービスを返さない
            if ps:
                out.append({"channel": s["channel"], "programs": ps})
    return reply(out)


@app.get("/api/recorded")
async def get_recorded(ruleId: int | None = None, limit: int = 24):
    records = [r for r in recorded if ruleId is None or r.get("ruleId") == ruleId]
    return reply({"records": records[:limit], "total": len(records)})


@app.get("/api/recording")
async def get_recording():
    return reply({"records": recording, "total": len(recording)})


@app.get("/api/recorded/{id}")
async def get_recorded_one(id: int):
    r = find(recorded + recording, id)
    return reply(r) if r else not_found()


@app.delete("/api/recorded/{id}")
async def delete_recorded(id: int):
    recorded[:] = [r for r in recorded if r["id"] != id]
    return reply(OK)


@app.put("/api/recorded/{id}/{action:str}")
async def protect_recorded(id: int, action: str):
    r = find(recorded, id)
    if not r or action not in ("protect", "unprotect"):
        return not_found()
    r["isProtected"] = action == "protect"
    return reply(OK)


@app.get("/api/videos/{id}")
async def get_video(id: int):
    # Rangeの要求はFileResponseが処理する
    return (
        FileResponse(video_ts[id], media_type="video/mp2t")
        if id in video_ts
        else not_found()
    )


@app.get("/api/videos/{id}/duration")
async def get_video_duration(id: int):
    return (
        reply({"duration": ts.duration(video_ts[id])})
        if id in video_ts
        else not_found()
    )


@app.get("/api/streams/live/{channel_id}/m2ts")
async def get_live(channel_id: int, mode: int = 0):
    # data/api/channels.jsonに無い放送局（別のサーバーでアプリが最後に見ていた局など）もdefault_tsを流す
    t = ts.timeline(live_ts(channel_id))
    log.info(
        "  live %d -> %s mode=%d %.1f Mbps",
        channel_id,
        t.path.name,
        mode,
        t.size * 8 / t.duration / 1e6,
    )
    return StreamingResponse(ts.live(t), media_type="video/mp2t")


@app.get("/api/thumbnails/{id}")
async def get_thumbnail(id: int):
    return not_found()


@app.get("/api/storages")
async def get_storages():
    return reply(
        {
            "items": [
                {
                    "name": "recorded",
                    "available": 1_500_000_000_000,
                    "used": 500_000_000_000,
                    "total": 2_000_000_000_000,
                }
            ]
        }
    )


RESERVE_TYPES = {
    "normal": lambda r: not (r["isSkip"] or r["isConflict"] or r["isOverlap"]),
    "conflict": lambda r: r["isConflict"],
    "skip": lambda r: r["isSkip"],
    "overlap": lambda r: r["isOverlap"],
}


@app.get("/api/reserves")
async def get_reserves(type: str = "all", limit: int = 24):
    found = sorted(
        filter(RESERVE_TYPES.get(type), reserves), key=lambda r: r["startAt"]
    )
    return reply({"reserves": found[:limit], "total": len(found)})


@app.post("/api/reserves")
async def add_reserve(request: Request):
    b = await body(request)
    if "programId" in b:
        p = program_by_id.get(b["programId"])
        if not p:
            return reply(
                {
                    "code": 500,
                    "message": "program not found",
                    "errors": "ProgramNotFound",
                },
                500,
            )
        r = program_reserve(p, allowEndLack=b.get("allowEndLack", True))
    else:
        t = b["timeSpecifiedOption"]
        r = time_reserve(t["channelId"], t["startAt"], t["endAt"], t.get("name", ""))
    reserves.append(r)
    return reply({"reserveId": r["id"]}, 201)


@app.delete("/api/reserves/{id}")
async def delete_reserve(id: int):
    r = find(reserves, id)
    if not r:
        return not_found()
    # EPGStationは手動の予約を削除し、ルールの予約を除外にする
    if r.get("ruleId"):
        r["isSkip"] = True
    else:
        reserves.remove(r)
    return reply(OK)


@app.delete("/api/reserves/{id}/skip")
async def unskip_reserve(id: int):
    r = find(reserves, id)
    if not r:
        return not_found()
    r["isSkip"] = False
    return reply(OK)


@app.get("/api/rules")
async def get_rules(limit: int = 24):
    return reply({"rules": rules[:limit], "total": len(rules)})


@app.get("/api/rules/{id}")
async def get_rule(id: int):
    r = find(rules, id)
    return reply(r) if r else not_found()


@app.post("/api/rules")
async def add_rule(request: Request):
    rule = await body(request)
    rule["id"] = new_id()
    rules.append(rule)
    make_rule_reserves(rule)
    return reply({"ruleId": rule["id"]}, 201)


@app.put("/api/rules/{id}")
async def update_rule(id: int, request: Request):
    old = find(rules, id)
    if not old:
        return not_found()
    rule = await body(request)
    rule["id"] = id
    rules[rules.index(old)] = rule
    remake_rule_reserves(rule)
    return reply(OK)


@app.put("/api/rules/{id}/{action:str}")
async def enable_rule(id: int, action: str):
    rule = find(rules, id)
    if not rule or action not in ("enable", "disable"):
        return not_found()
    rule["reserveOption"]["enable"] = action == "enable"
    remake_rule_reserves(rule)
    return reply(OK)


@app.get("/mock/reserve")
async def add_soon_reserve(request: Request):
    """動作確認用。今から`in`秒後に始まり`dur`秒続く時間指定予約を追加する"""
    q = request.query_params
    start = now_ms() + int(q.get("in", 60)) * 1000
    r = time_reserve(
        int(q["channelId"]),
        start,
        start + int(q.get("dur", 600)) * 1000,
        q.get("name", "mock reserve"),
    )
    reserves.append(r)
    return reply(r)
