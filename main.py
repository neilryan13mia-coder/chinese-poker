"""
Chinese Poker (Pusoy) — Online multiplayer PWA-ready
"""
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel
from typing import Dict, List, Optional
import random, string, asyncio, uuid, time
from pathlib import Path

app = FastAPI()
BASE = Path(__file__).parent
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")

class CreateRoomReq(BaseModel):
    name: str
    bet: int = 10

class JoinRoomReq(BaseModel):
    name: str

class Room:
    def __init__(self, code: str, host_name: str, bet: int):
        self.code = code
        self.bet = bet
        self.players: Dict[str, dict] = {}
        self.order: List[str] = []
        self.banker_id: Optional[str] = None
        self.phase = "waiting"
        self.deck: List[dict] = []
        self.round = 0
        self.created_at = time.time()
        self.last_activity = time.time()
        self.lock = asyncio.Lock()

    def player_count(self):
        return len(self.players)

    def reset_round(self):
        self.deck = make_deck()
        random.shuffle(self.deck)
        for pid in self.order:
            p = self.players[pid]
            p["hand"] = self.deck[:13]
            self.deck = self.deck[13:]
            p["front"] = None
            p["middle"] = None
            p["back"] = None
            p["ready"] = False
            p["result"] = None
        self.phase = "setting"

    def new_round(self):
        self.round += 1
        if self.banker_id is None:
            self.banker_id = random.choice(self.order)
        else:
            idx = self.order.index(self.banker_id)
            self.banker_id = self.order[(idx + 1) % len(self.order)]
        self.reset_round()

    def public_state(self, viewer_id: str = None):
        st = {
            "code": self.code,
            "bet": self.bet,
            "phase": self.phase,
            "round": self.round,
            "banker_id": self.banker_id,
            "player_count": self.player_count(),
            "players": [],
        }
        for pid in self.order:
            p = self.players[pid]
            st["players"].append({
                "id": pid,
                "name": p["name"],
                "is_banker": pid == self.banker_id,
                "ready": p["ready"],
                "has_result": p["result"] is not None,
                "result": p["result"] if p["result"] is not None else None,
            })
        if viewer_id and viewer_id in self.players:
            me = self.players[viewer_id]
            st["me"] = {
                "id": viewer_id,
                "name": me["name"],
                "hand": me["hand"],
                "front": me["front"],
                "middle": me["middle"],
                "back": me["back"],
                "ready": me["ready"],
                "result": me["result"],
                "bet": me.get("bet", self.bet),
            }
        return st

rooms: Dict[str, Room] = {}

SUITS = ["spades", "hearts", "clubs", "diamonds"]
RANKS = ["ace", "2", "3", "4", "5", "6", "7", "8", "9", "10", "jack", "queen", "king"]

def make_deck():
    deck = []
    for s in SUITS:
        for r in RANKS:
            val = 14 if r == "ace" else 13 if r == "king" else 12 if r == "queen" else 11 if r == "jack" else int(r)
            deck.append({"suit": s, "rank": r, "val": val})
    return deck

def eval_5(cards):
    vals = sorted([c["val"] for c in cards], reverse=True)
    suits = [c["suit"] for c in cards]
    is_flush = len(set(suits)) == 1
    is_straight = (vals[0] - vals[4] == 4 and len(set(vals)) == 5) or vals == [14, 5, 4, 3, 2]
    counts = {}
    for v in vals:
        counts[v] = counts.get(v, 0) + 1
    groups = sorted(counts.items(), key=lambda x: (-x[1], -x[0]))
    if is_straight and is_flush:
        return (9, [5, 4, 3, 2, 1]) if vals == [14, 5, 4, 3, 2] else (8, vals)
    if groups[0][1] == 4: return (7, [groups[0][0], groups[1][0]])
    if groups[0][1] == 3 and groups[1][1] == 2: return (6, [groups[0][0], groups[1][0]])
    if is_flush: return (5, vals)
    if is_straight: return (4, vals)
    if groups[0][1] == 3: return (3, [groups[0][0]] + [v for v, _ in groups[1:]])
    if groups[0][1] == 2 and len(groups) > 1 and groups[1][1] == 2:
        return (2, [groups[0][0], groups[1][0], groups[2][0]])
    if groups[0][1] == 2: return (1, [groups[0][0]] + [v for v, _ in groups[1:]])
    return (0, vals)

def eval_3(cards):
    vals = sorted([c["val"] for c in cards], reverse=True)
    counts = {}
    for v in vals: counts[v] = counts.get(v, 0) + 1
    groups = sorted(counts.items(), key=lambda x: (-x[1], -x[0]))
    if groups[0][1] == 3: return (3, [groups[0][0]])
    if groups[0][1] == 2: return (1, [groups[0][0], groups[1][0]])
    return (0, vals)

def is_foul(front, middle, back):
    return eval_3(front) >= eval_5(middle) or eval_5(middle) >= eval_5(back)

def compare_hands(a, b):
    for ea, eb in zip(a, b):
        if ea != eb: return 1 if ea > eb else -1
    return 0

@app.get("/")
async def index():
    return FileResponse(BASE / "static" / "index.html")

@app.get("/room/{code}")
async def room_page(code: str):
    return FileResponse(BASE / "static" / "index.html")

@app.post("/api/rooms")
async def create_room(req: CreateRoomReq):
    code = ''.join(random.choices(string.ascii_uppercase + string.digits, k=6))
    while code in rooms:
        code = ''.join(random.choices(string.ascii_uppercase + string.digits, k=6))
    room = Room(code, req.name, req.bet)
    rooms[code] = room
    pid = str(uuid.uuid4())
    room.players[pid] = {
        "name": req.name, "ws": None, "hand": [],
        "front": None, "middle": None, "back": None,
        "ready": False, "result": None, "bet": req.bet, "id": pid
    }
    room.order.append(pid)
    return {"room_code": code, "player_id": pid, "invite_url": f"/room/{code}", "state": room.public_state(pid)}

@app.get("/api/rooms/{code}")
async def get_room(code: str):
    if code not in rooms: raise HTTPException(404, "Room not found")
    return rooms[code].public_state()

@app.post("/api/rooms/{code}/join")
async def join_room(code: str, req: JoinRoomReq):
    if code not in rooms: raise HTTPException(404, "Room not found")
    room = rooms[code]
    if room.player_count() >= 4: raise HTTPException(400, "Room full (max 4)")
    if room.phase != "waiting": raise HTTPException(400, "Game already started")
    pid = str(uuid.uuid4())
    room.players[pid] = {
        "name": req.name, "ws": None, "hand": [],
        "front": None, "middle": None, "back": None,
        "ready": False, "result": None, "bet": room.bet, "id": pid
    }
    room.order.append(pid)
    return {"player_id": pid, "state": room.public_state(pid)}

async def broadcast(room: Room):
    for pid, p in room.players.items():
        if p["ws"]:
            try: await p["ws"].send_json({"type": "state", "state": room.public_state(pid)})
            except Exception: pass

@app.websocket("/ws/{room_code}/{player_id}")
async def ws_endpoint(ws: WebSocket, room_code: str, player_id: str):
    await ws.accept()
    if room_code not in rooms:
        await ws.send_json({"type": "error", "msg": "Room not found"}); await ws.close(); return
    room = rooms[room_code]
    if player_id not in room.players:
        await ws.send_json({"type": "error", "msg": "Not in room"}); await ws.close(); return
    room.players[player_id]["ws"] = ws
    room.last_activity = time.time()
    await broadcast(room)
    try:
        while True:
            data = await ws.receive_json()
            await handle_action(room, player_id, data)
    except WebSocketDisconnect:
        room.players[player_id]["ws"] = None
        await broadcast(room)

async def handle_action(room: Room, pid: str, data: dict):
    async with room.lock:
        t = data.get("type")
        ws = room.players[pid]["ws"]
        if t == "set_hand":
            if room.phase != "setting": return
            hand = room.players[pid]["hand"]
            idx = data.get("indices", [])
            if len(idx) != 13 or sorted(idx) != list(range(13)):
                if ws: await ws.send_json({"type": "error", "msg": "Invalid card selection"})
                return
            front, middle, back = [hand[i] for i in idx[:3]], [hand[i] for i in idx[3:8]], [hand[i] for i in idx[8:]]
            if is_foul(front, middle, back):
                if ws: await ws.send_json({"type": "error", "msg": "FOUL: Front <= Middle <= Back required"})
                return
            room.players[pid]["front"] = front
            room.players[pid]["middle"] = middle
            room.players[pid]["back"] = back
            room.players[pid]["ready"] = True
            if all(p["ready"] for p in room.players.values()):
                await resolve_showdown(room)
            await broadcast(room)
        elif t == "start_next_round":
            if room.phase not in ("round_over", "waiting"): return
            if room.player_count() < 2:
                if ws: await ws.send_json({"type": "error", "msg": "Kailangan at least 2 players"})
                return
            room.new_round()
            await broadcast(room)
        elif t == "set_bet":
            if room.phase != "setting": return
            room.players[pid]["bet"] = max(1, int(data.get("bet", room.bet)))
            await broadcast(room)

async def resolve_showdown(room: Room):
    banker = room.players[room.banker_id]
    results = {}
    for pid in room.order:
        if pid == room.banker_id: continue
        p = room.players[pid]
        f = compare_hands(eval_3(p["front"]), eval_3(banker["front"]))
        m = compare_hands(eval_5(p["middle"]), eval_5(banker["middle"]))
        b = compare_hands(eval_5(p["back"]), eval_5(banker["back"]))
        net = f + m + b
        bet = p.get("bet", room.bet)
        results[pid] = {"front": f, "middle": m, "back": b, "net": net, "amount": net * bet}
    banker_res = {
        "front": 0, "middle": 0, "back": 0,
        "net": -sum(r["net"] for r in results.values()),
        "amount": -sum(r["amount"] for r in results.values())
    }
    for pid in room.order:
        room.players[pid]["result"] = results.get(pid, banker_res)
    room.phase = "round_over"