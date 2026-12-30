#!/usr/bin/env python3
"""fe: play/observe Fire Emblem 8 (US) from the command line. Each call loads a savestate, acts, saves it."""
import argparse, json, os, re, struct, subprocess, sys, time, zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.append(HERE)
import fegba  # ROM text decoder

from versions import PROFILES, R, TERRAIN_KINDS, use

KEYS = {k: 1 << i for i, k in enumerate("A B SELECT START RIGHT LEFT UP DOWN R L".split())}

ARMY_SIZES = {"player": 62, "enemy": 50, "npc": 20}
TBL_DIR = os.path.join(HERE, "tbl")
UNIT_SIZE = 0x48
STATUS = {1: "poisoned", 2: "asleep", 3: "silenced", 4: "berserk"}
PHASES = {0x00: "player", 0x40: "npc", 0x80: "enemy"}
ACTED, DEAD, NOT_DEPLOYED, RESCUING, RESCUED = 2, 4, 8, 16, 32  # unit state bits
AWAY = 0x10000  # on the other route: cannot be picked for this battle


class Emu:
    def __init__(self, rom_path):
        self.rom_path = rom_path
        exe = os.path.join(HERE, "gbaserv")
        if not os.path.exists(exe):
            sys.exit("build first: run make in the fe-mcp folder")
        self.p = subprocess.Popen([exe, rom_path], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def cmd(self, line):
        self.p.stdin.write(line + "\n")
        self.p.stdin.flush()
        r = self.p.stdout.readline().strip()
        if not r.startswith("ok"):
            sys.exit(f"emulator: {r or 'died'} ({line})")
        return r[3:]

    def press(self, key, wait=20):
        self.cmd(f"key {KEYS[key]} 4 {wait}")

    def read(self, addr, n):
        return bytes.fromhex(self.cmd(f"read {addr:x} {n}"))

    def u16(self, a): return struct.unpack("<H", self.read(a, 2))[0]
    def u32(self, a): return struct.unpack("<I", self.read(a, 4))[0]


class Names:
    def __init__(self, rom_path):
        self.rom = fegba.Rom(rom_path)
        if self.rom.code not in PROFILES:
            sys.exit(f"unsupported ROM {self.rom.code}; supported: {', '.join(PROFILES)}")
        use(self.rom.code)
        self.decode = None
        if R.tbl:  # translated ROMs draw their own character set; FEBuilderGBA ships the code tables
            table = fegba.load_tbl_file(os.path.join(TBL_DIR, R.tbl))
            self.decode = {code: ch for ch, code in table.items()}
        self.items = self.rom.p32(R.item_table)
        self.terrains = self.rom.p32(R.terrain_names)

    def text(self, tid):
        b = self.rom.text_bytes(tid)
        return f"text:{tid:#x}" if b is None else self.chars(b)

    def chars(self, b):
        if self.decode is None:
            return re.sub(r"@[0-9A-F]{4}", "", fegba.bytes_to_str(b)).strip()
        out, i = [], 0
        while i < len(b):
            if b[i] >= 0x81 and i + 1 < len(b):
                pair = (b[i], b[i + 1])
                out.append(self.decode.get(pair) or bytes(pair).decode("shift_jis", "replace"))
                i += 2
            else:
                if b[i] >= 0x20:
                    out.append(chr(b[i]))
                i += 1
        return "".join(out).strip()

    def rom_name(self, ptr):  # character / class struct: u16 name text id at +0
        return self.text(self.rom.u16(ptr - 0x08000000))

    def item(self, iid): return self.text(self.rom.u16(self.items + iid * 36))
    def objective(self, chapter):
        if R.chapter_table is None:
            return None
        return self.text(self.rom.u16(self.rom.p32(R.chapter_table) + chapter * 148 + 0x88))

    def chapter(self, index):
        """(number as the game shows it, or "", title) of a chapter table entry."""
        entry = self.rom.p32(R.chapter_table) + index * 148
        title = self.text(self.rom.u16(entry + 0x72))
        number = self.rom.u8(entry + 0x80) // 2
        if index == 0:
            return "0", title
        if index == 5:
            return "5x", title
        return (str(number) if index <= 34 and number else ""), title

    def chapter_label(self, index):
        number, title = self.chapter(index)
        head = "Prologue" if number == "0" else f"Chapter {number}" if number else ""
        return " ".join(x for x in (head, title) if x)

    def visit_spots(self, chapter):
        """(x, y) of the chapter's villages and houses, from its location events."""
        rom = self.rom
        plist = rom.u8(rom.p32(R.chapter_table) + chapter * 148 + 116)
        entry = rom.p32(rom.p32(rom.p32(R.event_table) + plist * 4) + 8)
        out = []
        while rom.u16(entry):
            if rom.u16(entry) in (5, 6) and rom.u16(entry + 10) == 0x10:  # the "visit" command
                out.append((rom.u8(entry + 8), rom.u8(entry + 9)))
            entry += 12
        return out

    def talks(self, chapter):
        """(speaker, listener) character numbers of the chapter's talk events."""
        rom = self.rom
        plist = rom.u8(rom.p32(R.chapter_table) + chapter * 148 + 116)
        entry = rom.p32(rom.p32(rom.p32(R.event_table) + plist * 4) + 4)
        out = []
        while rom.u32(entry):
            out.append((rom.u8(entry + 8), rom.u8(entry + 9)))
            entry += 16
        return out

    def terrain(self, tid):
        if not R.tbl:
            return self.text(self.rom.u16(self.terrains + tid * 2))
        at = self.rom.p32(self.terrains + tid * 4)  # Japanese-based ROMs keep plain strings here
        return self.chars(bytes(self.rom.d[at:self.rom.d.index(0, at)]))


def read_rows(emu, addr, w, h):
    table = emu.u32(addr)
    return [list(emu.read(emu.u32(table + 4 * y), w)) for y in range(h)]


def read_units(emu, names, everyone=False, dead=False):
    """Units on the field; with `everyone`, also those not deployed for this battle; with `dead`, only the
    player's units that have fallen."""
    units = []
    for side, base in (("player", R.players), ("enemy", R.enemies), ("npc", R.npcs)):
        count = ARMY_SIZES[side]
        data = emu.read(base, count * UNIT_SIZE)
        for i in range(count):
            u = data[i * UNIT_SIZE:(i + 1) * UNIT_SIZE]
            char, cls, state = struct.unpack_from("<II4xI", u, 0)
            if not char or (not (state & DEAD and side == "player") if dead
                            else state & (DEAD if everyone else DEAD | NOT_DEPLOYED)):
                continue
            items = [(x & 0xFF, x >> 8) for x in struct.unpack_from("<5H", u, 0x1E)]
            units.append(dict(
                side=side, deployed=not state & NOT_DEPLOYED, away=bool(state & AWAY), name=names.rom_name(char), cls=names.rom_name(cls), class_id=names.rom.u8(cls - 0x08000000 + 4),
                x=struct.unpack_from("b", u, 0x10)[0], y=struct.unpack_from("b", u, 0x11)[0],
                lv=u[8], exp=u[9], hp=u[0x13], max_hp=u[0x12],
                str=u[0x14], skl=u[0x15], spd=u[0x16], deff=u[0x17], res=u[0x18], lck=u[0x19],
                items=[dict(id=i_, name=names.item(i_), uses=n) for i_, n in items if i_],
                mov=names.rom.u8(cls - 0x08000000 + 0x12) + u[0x1D],
                ranks=list(u[0x28:0x30]),
                con=names.rom.u8(cls - 0x08000000 + 0x11) + names.rom.u8(char - 0x08000000 + 0x13) + struct.unpack_from("b", u, 0x1A)[0], cost_ptr=names.rom.u32(cls - 0x08000000 + 0x38),
                acted=bool(state & ACTED), rescued=bool(state & RESCUED), id=u[0x0B],
                tag=side[0].upper() + str(u[0x0B] & 0x3F),  # the slot: a later reinforcement can reuse it
                boss=bool(names.rom.u32(char - 0x08000000 + 0x28) & 0x8000),
                pid=names.rom.u8(char - 0x08000000 + 4),
                carried_id=u[0x1B] if state & RESCUING else 0, status=STATUS.get(u[0x30] & 15)))
    return units


def read_state(emu, names):
    w, h = struct.unpack("<HH", emu.read(R.map_size, 4))
    if not (0 < w <= 64 and 0 < h <= 64) or not 0x02000000 <= emu.u32(R.map_terrain) < 0x02040000:
        return None  # no map loaded
    from actions import Game
    if not Game(emu, names).map_open():
        return None  # title screen etc.: RAM still holds the last map
    play = emu.read(R.play_st, 0x14)
    terrain = read_rows(emu, R.map_terrain, w, h)
    everyone = read_units(emu, names)
    for u in everyone:
        u["carrying"] = next((o["name"] for o in everyone if o["id"] == u["carried_id"]), None)
    units = [u for u in everyone if not u["rescued"] and u["x"] >= 0]  # HIDDEN is also set on the selected unit
    if play[0x0D]:  # fog of war: only report what the player can see
        fog = read_rows(emu, R.map_fog, w, h)
        units = [u for u in units if u["side"] == "player" or fog[u["y"]][u["x"]]]
    state_of_tile = {3: "open", 5: "open", 4: "visited", 37: "destroyed"}
    spots = [(x, y, state_of_tile[terrain[y][x]]) for x, y in names.visit_spots(play[0x0E])
             if x < w and y < h and terrain[y][x] in state_of_tile]
    fallen = [u["name"] for u in read_units(emu, names, dead=True)]
    return dict(chapter_name=names.chapter_label(play[0x0E]), visits=spots, fallen=fallen,
                chapter=play[0x0E], objective=names.objective(play[0x0E]), turn=struct.unpack_from("<H", play, 0x10)[0], phase=PHASES.get(play[0x0F], hex(play[0x0F])),
                fog=bool(play[0x0D]), width=w, height=h,
                cursor=list(struct.unpack("<hh", emu.read(R.cursor, 4))),
                terrain=terrain, terrain_kinds={t: TERRAIN_KINDS.get(t, "") for t in sorted({c for r in terrain for c in r})},
                terrain_names={t: names.terrain(t) if any(c.isalnum() for c in names.terrain(t)) else "无" for t in sorted({c for r in terrain for c in r})},
                units=units)


# one map character per terrain name; anything not listed is shown as '?'
SYMBOLS = {"Plains": ".", "Road": "=", "Forest": "T", "Thicket": "%", "Mountain": "^", "Peak": "M",
           "River": "~", "Sea": "W", "Lake": "w", "Bridge": "H", "Fort": "F", "Gate": "G", "Throne": "K",
           "Village": "V", "House": "h", "Armory": "a", "Vendor": "v", "Wall": "#", "Cliff": "X",
           "Floor": "_", "Closed": "x", "EmptyChest": "c", "Ruins": "r", "None": "-", "Pillar": "I", "Door": "D", "Stairs": "S", "Sand": ",", "Desert": ":", "Chest": "C"}


def objective_line(s):
    parts = [s["objective"]] if s["objective"] else []
    spots = [f"{x},{y}" for y, row in enumerate(s["terrain"]) for x, t in enumerate(row)
             if s["terrain_kinds"][t] in ("Gate", "Throne")]
    if spots:
        parts.append(f"seize tile: {' '.join(spots)}")
    bosses = [f"{u['tag']} @({u['x']},{u['y']})" for u in s["units"] if u["boss"] and u["side"] == "enemy"]
    if bosses:
        parts.append(f"boss: {' '.join(bosses)}")
    return "Objective: " + (" | ".join(parts) or "unknown")


def unit_line(s, u, stats):
    items = ", ".join(f"{i['name']}({i['uses']})" for i in u["items"]) or "-"
    flags = ((" [boss]" if u["boss"] and u["side"] == "enemy" else "") + (f" [{u['status']}]" if u["status"] else "")
             + (f" [carrying {u['carrying']}]" if u["carrying"] else "") + (" [acted]" if u["acted"] else ""))
    detail = (f" Lv{u['lv']} Str{u['str']} Skl{u['skl']} Spd{u['spd']} Def{u['deff']} Res{u['res']} Lck{u['lck']} "
              f"Con{u['con']} Mov{u['mov']}" if stats else "")
    return (f"{u['tag']:<4}{u['name']} ({u['cls']}) @({u['x']},{u['y']}) on "
            f"{s['terrain_names'][s['terrain'][u['y']][u['x']]]} HP {u['hp']}/{u['max_hp']}{detail} | {items}{flags}")


def weapon_table(names, units):
    """The printed numbers of every weapon on the field, for the player's own arithmetic."""
    out, seen = [], set()
    for u in units:
        for item in u["items"]:
            at = names.items + item["id"] * 36
            enc = names.rom.u8(at + 0x19)
            if item["id"] in seen or not names.rom.u32(at + 8) & 1:  # IA_WEAPON
                continue
            seen.add(item["id"])
            might, hit, weight, crit = (names.rom.u8(at + o) for o in (0x15, 0x16, 0x17, 0x18))
            lo, hi = enc >> 4, enc & 15
            out.append(f"{item['name']} Mt{might} Hit{hit} Crit{crit} Wt{weight} Rng{lo if lo == hi else f'{lo}-{hi}'}"
                       + (" (effective vs some classes)" if names.rom.u32(at + 0x10) else ""))
    return "Weapons: " + "; ".join(out)


def overview(s):
    """Villages and houses with what became of them, and the player's fallen."""
    out = []
    if s.get("visits"):
        out.append("Villages/houses: " + " | ".join(f"({x},{y}) {what}" for x, y, what in s["visits"]))
    if s.get("fallen"):
        out.append("Fallen: " + ", ".join(s["fallen"]))
    return out


def render(s, stats=True, names=None):
    tags = {}
    for u in s["units"]:
        tags[(u["x"], u["y"])] = u["tag"]
    out = [f"{s['chapter_name']} | Turn {s['turn']} | {s['phase']} phase | "
           f"map {s['width']}x{s['height']}{' | fog' if s['fog'] else ''}", objective_line(s)]
    if s["turn"] == 0:
        out.append("(turn 0: opening cutscene, units are scripted actors)")
    out.append("    " + "".join(f"{x:<3}" for x in range(s["width"])))
    used = {}
    for y, row in enumerate(s["terrain"]):
        cells = []
        for x, t in enumerate(row):
            name = s["terrain_names"][t]
            sym = SYMBOLS.get(s["terrain_kinds"][t], "?")
            used.setdefault(sym, set()).add(name)
            cells.append(tags.get((x, y), sym).ljust(3))
        out.append(f"{y:>3} " + "".join(cells).rstrip())
    out.append("Terrain: " + "  ".join(f"{k}={'/'.join(sorted(v))}" for k, v in used.items()))
    out += overview(s)
    out += [unit_line(s, u, stats) for u in s["units"]]
    if stats and names:
        out.append(weapon_table(names, s["units"]))
    return "\n".join(out)


def tile(text):
    x, y = text.split(",")
    return int(x), int(y)


def act(a, game):
    """Run a semantic command. Returns True if the game advanced and the session should be saved."""
    from actions import changes, runs
    game.then = getattr(a, "then", None)
    game.send = getattr(a, "send", None)
    if a.command == "range":
        u, tiles, targets, threats, heals = game.range(a.unit)
        danger = {t for hit in threats.values() for t in hit}
        print(f"{u['tag']} {u['name']} at ({u['x']},{u['y']}) can move to (! = an enemy can attack it next turn): "
              + runs(tiles, danger))
        for tag, spots in targets.items():
            print(f"can attack {tag} from: {runs(spots, danger)}")
        for (staff, tag), spots in heals.items():
            print(f"can use {staff} on {tag} from: {runs(spots, danger)}")
        for tag, hit in threats.items():
            inside = [t for t in tiles if t in hit]
            if inside:
                print(f"  {tag} can attack: {runs(inside)}")
        return False
    if not (a.command == "attack" and a.preview):
        game.configure()
    if a.command == "attack":
        before, f = game.attack(a.unit, a.target, a.source, a.weapon, a.preview)
        line = lambda h: f"{h['dmg']} dmg x{h['hits']}, hit {h['hit']}%, crit {h['crit']}%"
        if a.preview:
            print(f"{f['attacker']} -> {f['target']} with {f['weapon']} from {tuple(f['source'])}: {line(f['attack'])}")
            print("counter: " + (line(f["counter"]) if f["counter"] else "none"))
            return False
        print(f"{f['attacker']} attacked {f['target']} with {f['weapon']} from {tuple(f['source'])}")
    elif a.command == "seize":
        before = game.seize(a.unit, a.at)
        print("seized: chapter cleared" if not game.map_open() else "seized (the map is still running; check `state`)")
    elif a.command == "use":
        before = game.use(a.unit, a.item, a.at)
    elif a.command in ("visit", "chest", "door"):
        before = game.at_place(a.command.title(), a.unit, a.at)
    elif a.command in ("talk", "rescue"):
        before = game.interact(a.command.title(), a.unit, a.target, a.source)
    elif a.command == "drop":
        before = game.drop(a.unit, a.dest, a.source)
    elif a.command == "staff":
        before = game.staff(a.unit, a.target, a.staff, a.source, a.to, a.item)
    elif a.command == "trade":
        before = game.trade(a.unit, a.target, a.give, a.take, a.source)
    elif a.command == "end":
        before = game.end_turn()
    else:
        before = game.wait(a.unit, a.dest if a.command == "move" else None)
    for line in game.battle_report():
        print(line)
    print("\n".join(changes(before, read_state(game.emu, game.names))))
    return True


def build_parser():
    ap = argparse.ArgumentParser(prog="fe", description=__doc__)
    ap.add_argument("--rom", default=os.environ.get("FE_ROM"), required=not os.environ.get("FE_ROM"))
    ap.add_argument("--session", help="savestate file (default: one per game)")
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("new", help="power on, start a new game, stop early in the opening")
    p.add_argument("--mode", choices=["easy", "normal", "hard"], default="normal", help="easy forces the tutorial")
    sub.add_parser("skip", help="skip cutscenes until the first player turn of the chapter")
    sub.add_parser("next", help="from the world map, march to the next battle")
    p = sub.add_parser("loadsav", help="power on with a cartridge save (.sav) and load one of its records")
    p.add_argument("path")
    p.add_argument("--slot", type=int, choices=[1, 2, 3], help="record to load (default: what A on the title menu does)")
    p = sub.add_parser("savestate", help="keep an instant savestate under a name")
    p.add_argument("name")
    p = sub.add_parser("loadstate", help="go back to an instant savestate (a name, or a .ss file)")
    p.add_argument("name")
    sub.add_parser("states", help="list the instant savestates")
    p = sub.add_parser("deploy", help="on the preparations screen: choose who fights")
    p.add_argument("--add", action="append", default=[], metavar="UNIT")
    p.add_argument("--remove", action="append", default=[], metavar="UNIT")
    p = sub.add_parser("items", help="on the preparations screen: move a unit's items to and from the convoy")
    p.add_argument("unit")
    p.add_argument("--store", action="append", default=[], metavar="ITEM")
    p.add_argument("--take", action="append", default=[], metavar="ITEM")
    sub.add_parser("start", help="on the preparations screen: start the battle")
    p = sub.add_parser("shop", help="on the preparations screen: the armory (no flags: just list the goods)")
    p.add_argument("unit", nargs="?")
    p.add_argument("--buy", action="append", default=[], metavar="ITEM")
    p.add_argument("--sell", action="append", default=[], metavar="ITEM")
    p = sub.add_parser("prepuse", help="on the preparations screen: use a stat booster or promotion item")
    p.add_argument("unit")
    p.add_argument("item")
    p.add_argument("--to", help="the class to promote into")
    sub.add_parser("map", help="on the preparations screen: the field, enemies and starting tiles")
    p = sub.add_parser("swap", help="on the preparations screen: change a unit's starting tile")
    p.add_argument("unit")
    p.add_argument("dest", type=tile, metavar="X,Y")
    p = sub.add_parser("record", help="on the preparations screen: record the game")
    p.add_argument("--slot", type=int, choices=[1, 2, 3], required=True)
    p.add_argument("--sav", help="also write the cartridge save to this new .sav file")
    p = sub.add_parser("state", help="print map and units")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("press", help="press keys in order: " + " ".join(KEYS))
    p.add_argument("keys", nargs="+", type=str.upper, choices=list(KEYS))
    p.add_argument("--wait", type=int, default=20, help="frames to run after each key (60 = 1s)")
    p = sub.add_parser("range", help="where a unit can move and which enemies it can reach")
    p.add_argument("unit")
    p = sub.add_parser("move", help="move a unit and end its action (Wait)")
    p.add_argument("unit")
    p.add_argument("dest", type=tile, metavar="X,Y")
    p = sub.add_parser("wait", help="end a unit's action where it stands")
    p.add_argument("unit")
    p = sub.add_parser("seize", help="move a lord onto the gate/throne and seize it")
    p.add_argument("unit")
    p.add_argument("--at", type=tile, metavar="X,Y")
    p = sub.add_parser("use", help="use an item from the unit's inventory (e.g. Vulnerary)")
    p.add_argument("unit")
    p.add_argument("item")
    p.add_argument("--at", type=tile, metavar="X,Y", help="move here first")
    sub.add_parser("tower", help="from the world map, go into the Tower of Valni")
    sub.add_parser("retreat", help="leave the tower from the map menu")
    p = sub.add_parser("answer", help="answer the yes/no question the game is asking")
    p.add_argument("choice", choices=("yes", "no"))
    p = sub.add_parser("attack", help="move next to an enemy and attack it")
    p.add_argument("unit")
    p.add_argument("target")
    p.add_argument("--from", dest="source", type=tile, metavar="X,Y", help="tile to attack from")
    p.add_argument("--weapon")
    p.add_argument("--preview", action="store_true", help="show the game's battle forecast, change nothing")
    for cmd, text in [("visit", "visit a village or house"), ("chest", "open a chest"), ("door", "open a door")]:
        p = sub.add_parser(cmd, help=text)
        p.add_argument("unit")
        p.add_argument("--at", type=tile, metavar="X,Y")
    for cmd, text in [("talk", "talk to an adjacent unit"), ("rescue", "pick up an adjacent ally")]:
        p = sub.add_parser(cmd, help=text)
        p.add_argument("unit")
        p.add_argument("target")
        p.add_argument("--from", dest="source", type=tile, metavar="X,Y")
    p = sub.add_parser("drop", help="put a carried unit down on a tile")
    p.add_argument("unit")
    p.add_argument("dest", type=tile, metavar="X,Y")
    p.add_argument("--from", dest="source", type=tile, metavar="X,Y")
    p = sub.add_parser("staff", help="use a staff")
    p.add_argument("unit")
    p.add_argument("target", nargs="?", help="unit (or door tile X,Y for Unlock); none for Fortify and Torch")
    p.add_argument("--staff")
    p.add_argument("--to", type=tile, metavar="X,Y", help="destination for Warp, spot to light for Torch")
    p.add_argument("--item", help="item to repair with Hammerne")
    p.add_argument("--from", dest="source", type=tile, metavar="X,Y")
    p = sub.add_parser("trade", help="swap items with an adjacent ally (ends the action)")
    p.add_argument("unit")
    p.add_argument("target")
    p.add_argument("--give", action="append", default=[], metavar="ITEM")
    p.add_argument("--take", action="append", default=[], metavar="ITEM")
    p.add_argument("--from", dest="source", type=tile, metavar="X,Y")
    for cmd in ("use", "visit", "chest", "door", "talk", "rescue", "drop", "trade"):
        sub.choices[cmd].add_argument("--then", type=tile, metavar="X,Y",
                                      help="mounted units: move here with the movement left afterwards")
    for cmd in ("chest", "visit"):
        sub.choices[cmd].add_argument("--send", metavar="ITEM",
                                      help="if the inventory is full, send this to the convoy instead of the new item")
    sub.add_parser("end", help="end your turn and play until your next one")
    p = sub.add_parser("run", help="let the game run")
    p.add_argument("frames", type=int)
    p = sub.add_parser("shot", help="save a PNG screenshot (fallback for screens state can't describe)")
    p.add_argument("path")
    return ap


def states_dir(a, names):
    base = os.environ.get("FE_STATES") or os.path.join(os.path.dirname(os.path.abspath(session_path(a, names))), "states")
    return os.path.join(base, names.rom.code)


def state_file(a, names, name):
    """The file of a named savestate; names are plain words, not paths."""
    from actions import ActionError
    if not re.fullmatch(r"[\w\- .]{1,64}", name) or name.startswith("."):
        raise ActionError(f"'{name}' is not a usable state name (letters, digits, spaces, - _ .)")
    return os.path.join(states_dir(a, names), name + ".ss")


AUTO_STATES = 8  # turns kept by the automatic savestates


def turn_of(emu, names):
    """(chapter, turn) while the player's turn is on the map, else None."""
    s = read_state(emu, names)
    return (s["chapter"], s["turn"]) if s and s["phase"] == "player" and s["turn"] >= 1 else None


def auto_state(a, emu, names, turn):
    """Keep the start of this turn as a savestate, and drop the oldest beyond AUTO_STATES."""
    floor = turn[0] - 35 if 36 <= turn[0] <= 43 else 0
    where = f"tower{floor}" if floor else f"ch{names.chapter(turn[0])[0] or turn[0]}"
    name = f"auto-{where}-turn{turn[1]}"
    path = state_file(a, names, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    emu.cmd("run 2")  # draws the picture kept inside the state
    emu.cmd(f"snap {os.path.abspath(path)}")
    folder = os.path.dirname(path)
    kept = sorted((os.path.join(folder, f) for f in os.listdir(folder) if re.fullmatch(r"auto-(ch|tower)\w+-turn\d+\.ss", f)),
                  key=os.path.getmtime)
    for old in kept[:-AUTO_STATES]:
        os.remove(old)
    print(f"start of this turn saved as savestate {name}")


def world_map(game):
    # the radar (minimap) is up only while the map waits for the player, not during narration on the same art
    return not game.map_open() and any(name == "Gmap Rader" for name, *_ in game.procs())


def game_cleared(emu):
    return bool(emu.read(R.play_st + 0x14, 1)[0] & 0x20)


CLEARED = ("This record has already cleared the game: no story battle is left on the world map. enter_tower goes "
           "into the Tower of Valni; for the story, load another record slot")


def load_record(emu, names, path, slot):
    """From power-on: title, "读取记录", the record list, the record."""
    from actions import ActionError, Game
    game = Game(emu, names)

    def menu():
        for name, start, cur, _, p in game.procs():
            if name == "savemenu":
                return (cur - start) // 8, p
        return None

    if not os.path.isfile(path):
        raise ActionError(f"no such file: {path}")
    emu.cmd(f"sav {os.path.abspath(path)}")
    emu.cmd("run 600")
    for _ in range(5):  # the US and Japanese openings take a different number of presses
        emu.press("START", 200)
        title = menu()
        if title:
            emu.cmd("run 60")
            break
    title = menu()
    if not title:
        raise ActionError("the title menu did not appear")
    if not title[1][0x30] & 0x0A:  # the menu's option bits: no "读取记录" / "删除记录" entries
        raise ActionError("this file holds no record for this ROM (blank, damaged, or another game's save)")
    suspended = title[1][0x30] & 0x01  # "继续中断" comes first when the save holds a suspended battle
    if not slot:
        emu.press("A", 300)  # what pressing A on the title menu does
        if suspended:
            emu.press("A", 300)  # "继续中断" asks once more, on a screen of its own
            emu.cmd("run 120")
            if not game.map_open():
                raise ActionError("the suspended battle did not resume; give a record slot instead")
            game.settle(60 * 30)
            return "resumed the suspended battle"
    else:
        if suspended:
            emu.press("DOWN", 30)
        emu.press("A", 200)
    records = menu()
    if not records or records[0] == title[0]:
        raise ActionError("this save holds no record that could be loaded")
    if slot:
        for _ in range(4):
            now = menu()[1][0x2C]
            if now == slot - 1:
                break
            emu.press("DOWN" if now < slot - 1 else "UP", 30)
        if menu()[1][0x2C] != slot - 1:
            raise ActionError(f"slot {slot} holds no record")
    emu.press("A", 300)
    if suspended:  # "the suspended battle will be lost" — the cursor starts on 取消
        emu.press("LEFT", 30)
        emu.press("A", 300)
    emu.cmd("run 120")
    if menu() and menu()[0] == records[0]:
        raise ActionError("the record did not load")
    return f"loaded the record in slot {slot}" if slot else "loaded the record last used"


def session_path(a, names):
    return a.session or os.environ.get("FE_SESSION") or os.path.join(HERE, "session.ss" if names.rom.code == "BE8E" else f"session-{names.rom.code}.ss")


def skip_scenes(game):
    from actions import ActionError
    emu, names = game.emu, game.names
    from prep import Prep
    for _ in range(60):
        if Prep(emu, names).active():
            return  # START would begin the battle before anyone was chosen
        st = read_state(emu, names)
        if st and st["turn"] >= 1 and st["phase"] == "player":
            break
        emu.press("START", 200)
        if Prep(emu, names).active():
            return
        emu.press("A", 100)
    else:
        print("still not at a player turn")
        return
    if game.settle(60 * 60):
        try:
            game.configure()
        except ActionError as err:
            print(f"note: {err}")


def travel(game):
    """From the world map, march to the next battle: L jumps the cursor to the destination, A goes there."""
    emu = game.emu
    from actions import ActionError
    from prep import Prep
    prep = Prep(emu, game.names)
    if world_map(game) and game_cleared(emu):
        raise ActionError(CLEARED)

    def arrived():
        if prep.active():
            emu.cmd("run 300")  # let the screen finish opening
            return True
        st = read_state(emu, game.names)
        if st and st["turn"] >= 1 and st["phase"] == "player":
            skip_scenes(game)
            return True
        return False

    emu.cmd("run 600")
    emu.press("L", 90)
    emu.press("A", 120)
    for _ in range(60):
        for key, wait in (("START", 200), ("A", 100)):
            if arrived():
                return True
            emu.press(key, wait)
    return arrived()


def save_png(ppm, path, scale=2):
    """The server writes PPM; scale it up and store it as PNG, with nothing but the standard library."""
    with open(ppm, "rb") as f:
        magic, w, h, depth, pixels = f.read().split(None, 4)
    w, h = int(w), int(h)
    rows = bytearray()
    for y in range(h):
        line = pixels[y * w * 3:(y + 1) * w * 3]
        wide = b"".join(line[x:x + 3] * scale for x in range(0, w * 3, 3))
        rows += (b"\0" + wide) * scale

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w * scale, h * scale, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(bytes(rows), 6)) + chunk(b"IEND", b""))


def tower_floors(emu):
    """How many floors of the Tower of Valni are open; the story opens them one by one."""
    bits = int.from_bytes(emu.read(R.tower_flags, 4), "little")
    floors = 1
    while floors < 8 and bits >> (0x71 - 101 + floors - 1) & 1:  # flag 0x70+N: the way past floor N is open
        floors += 1
    return floors


TOWER_NODE = (152, 56)  # where the Tower of Valni stands on the world map


def enter_tower(game):
    """From the world map, walk to the Tower of Valni and go in, as far as its preparations screen."""
    emu = game.emu
    from actions import ActionError
    from prep import Prep
    prep = Prep(emu, game.names)
    if not R.prep:
        raise ActionError("the tower is only supported on the FE8J base (the preparations screen is needed)")
    if not world_map(game):
        raise ActionError("the tower is entered from the world map")

    def cursor():
        p = next(p for name, _, _, _, p in game.procs() if name == "GmapCursor")
        return tuple(v >> 8 for v in struct.unpack_from("<ii", p, 0x38))

    for _ in range(100):
        dx, dy = (t - c for t, c in zip(TOWER_NODE, cursor()))
        if abs(dx) < 8 and abs(dy) < 8:
            break
        emu.press(("RIGHT" if dx > 0 else "LEFT") if abs(dx) >= 8 else ("DOWN" if dy > 0 else "UP"), 20)
    else:
        raise ActionError("could not move the world map cursor to the tower (not unlocked yet?)")
    idle = presses = 0
    emu.cmd("run 60")
    for _ in range(100):
        if prep.active():
            emu.cmd("run 300")
            return
        idle = idle + 1 if world_map(game) else 0
        if idle >= 3 and presses < 3:  # one press walks there, the next goes in
            emu.press("A", 60)
            idle, presses = 0, presses + 1
        emu.cmd("run 60")
    raise ActionError("could not get into the tower from here; look at a screenshot")


SEMANTIC = ("range", "move", "wait", "attack", "seize", "use", "end",
            "visit", "chest", "door", "talk", "rescue", "drop", "staff", "trade")
TOWER = ("tower", "answer", "retreat")


def execute(a, emu, names):
    """Run one parsed command on the session savestate. Progress is saved only if the command succeeds."""
    from actions import Game
    from report import situation
    game = Game(emu, names)
    session = session_path(a, names)
    if a.command == "new":
        emu.cmd("run 500")
        for key, wait in R.to_modes:
            emu.press(key, wait)
        for _ in range({"easy": 0, "normal": 1, "hard": 2}[a.mode]):
            emu.press("DOWN", 20)
        emu.press("A", 120)  # mode
        emu.press("A", 200)  # save slot
    elif a.command not in ("loadsav", "loadstate", "states"):
        if not os.path.exists(session):
            sys.exit("no session: start a new game, load a save or load a state first")
        emu.cmd(f"load {session}")

    from actions import ActionError
    from prep import Prep
    prep = Prep(emu, names)
    before = None if a.command in ("new", "loadsav", "loadstate", "states") else turn_of(emu, names)
    if a.command in SEMANTIC + ("next", "skip", "retreat") and game.question():
        raise ActionError("the game is asking a yes/no question: use answer first")
    if a.command in SEMANTIC + ("next", "retreat", "tower") and prep.active():
        raise ActionError("this is the preparations screen: use prep_deploy, prep_items or prep_start")

    save = a.command in ("new", "press", "skip", "run", "next", "loadsav", "loadstate", "deploy", "items", "start",
                         "shop", "prepuse", "swap", "record") + TOWER
    level = "full" if a.command in ("new", "skip", "next", "loadsav", "loadstate", "start", "tower", "answer") else "turn"
    before = read_state(emu, names) if a.command in SEMANTIC else None
    if a.command in SEMANTIC:
        save = act(a, game)
        after = read_state(emu, names)
        if before and after and after["chapter"] == before["chapter"]:
            level = "brief" if after["turn"] == before["turn"] else "turn"
        else:
            level = "full"
    elif a.command == "press":
        for k in a.keys:
            emu.press(k, a.wait)
    elif a.command in ("new", "skip"):
        skip_scenes(game)
    elif a.command == "loadsav":
        print(load_record(emu, names, a.path, a.slot))
        from actions import Game
        game = Game(emu, names)
        for _ in range(20):  # always stop somewhere known: world map, preparations or a map
            if Prep(emu, names).active() or game.map_open() or world_map(game):
                break
            emu.press("START", 200)
        opening = read_state(emu, names)
        if opening and opening["turn"] == 0:  # a record made before a battle starts with the chapter's opening
            skip_scenes(game)
            if Prep(emu, names).active():
                emu.cmd("run 300")
    elif a.command == "loadstate":
        path = a.name if a.name.endswith(".ss") and os.path.isfile(a.name) else state_file(a, names, a.name)
        if not os.path.isfile(path):
            raise ActionError(f"no savestate called '{a.name}'")
        emu.cmd(f"load {os.path.abspath(path)}")
        print(f"loaded savestate {a.name}")
    elif a.command == "savestate":
        path = state_file(a, names, a.name)
        replaced = os.path.exists(path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        emu.cmd("run 2")  # draws the picture kept inside the state; the session itself is not saved
        emu.cmd(f"snap {os.path.abspath(path)}")
        print(f"saved savestate {a.name}" + (" (replaced the old one)" if replaced else "") + f": {path}")
    elif a.command == "states":
        folder = states_dir(a, names)
        files = sorted((f for f in os.listdir(folder) if f.endswith(".ss")) if os.path.isdir(folder) else [],
                       key=lambda f: os.path.getmtime(os.path.join(folder, f)))
        print("\n".join(f"{f[:-3]}  ({time.strftime('%Y-%m-%d %H:%M', time.localtime(os.path.getmtime(os.path.join(folder, f))))})"
                        for f in files) or "no savestates yet")
    elif a.command == "deploy":
        prep.deploy(a.add, a.remove)
    elif a.command == "items":
        prep.items(a.unit, a.store, a.take)
    elif a.command == "start":
        prep.start()
    elif a.command == "shop":
        print(prep.shop(a.unit, a.buy, a.sell))
    elif a.command == "prepuse":
        print(prep.use(a.unit, a.item, a.to))
    elif a.command == "map":
        print(prep.map())
    elif a.command == "swap":
        print(prep.swap(a.unit, *a.dest))
    elif a.command == "record":
        print(prep.record(a.slot, a.sav))
    elif a.command == "next":
        if read_state(emu, names):
            raise ActionError("a map is still in progress")
        save = travel(game)
        if not save:
            raise ActionError("could not reach a next battle from this screen; look at a screenshot")
    elif a.command == "tower":
        if read_state(emu, names):
            raise ActionError("a map is still in progress")
        enter_tower(game)
    elif a.command == "answer":
        game.answer(a.choice == "yes")
    elif a.command == "retreat":
        game.retreat()
    elif a.command == "run":
        emu.cmd(f"run {a.frames}")
    elif a.command == "shot":
        emu.cmd("run 2")  # the frame buffer is not part of a savestate; render before grabbing (not saved)
        emu.cmd(f"shot {a.path}.ppm")
        save_png(a.path + ".ppm", a.path)
        os.remove(a.path + ".ppm")
    elif a.command == "state":
        s = read_state(emu, names)
        if a.json:
            print(json.dumps(s))
        else:
            print(situation(game))

    if save:
        emu.cmd(f"save {session}")
        turn = turn_of(emu, names)
        if turn and turn != before and a.command != "loadstate":  # a new turn has just begun
            auto_state(a, emu, names, turn)
    if a.command != "range" and save:
        print()
        print(situation(game, level))  # what things look like now, so no separate look is needed


def main():
    a = build_parser().parse_args()
    names = Names(a.rom)
    from actions import ActionError
    try:
        execute(a, Emu(a.rom), names)
    except ActionError as err:
        sys.exit(f"error: {err} (nothing changed)")


if __name__ == "__main__":
    main()
