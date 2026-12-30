"""The preparations screen (出击准备) before a battle: who deploys, and moving items to and from the convoy.

Like the rest of the tool it only presses keys; memory is read to know where the cursor is and to check that
each step did what it should. The screen addresses are known for FE8J-based ROMs only.
"""
import re
import struct

from actions import ActionError
from fe import read_units
from versions import R

UNIT_SIZE = 0x48
MAIN_STATE = 13            # AtMenu on its own five entries
CHOOSING, SUBMENU = 12, 28  # item screen: picking a unit / its six commands
TAKING, STORING = 15, 22    # convoy screen
CONVOY_SIZE = 100


class Prep:
    def __init__(self, emu, names):
        self.emu, self.names = emu, names
        from actions import Game
        self.game = Game(emu, names)

    # ------------------------------------------------------------------ reading
    def proc(self, script):
        """(state, bytes) of the process running this script, or None."""
        for _, start, cur, _, p in self.game.procs():
            if start == script:
                return (cur - start) // 8, p
        return None

    def at_menu(self):
        for name, start, cur, _, p in self.game.procs():
            if name == "AtMenu":
                return (cur - start) // 8, p
        return None

    def active(self):
        return bool(R.prep) and self.at_menu() is not None

    def require(self):
        if not R.prep:
            raise ActionError("the preparations screen is only supported on FE8J-based ROMs")
        if not self.at_menu():
            raise ActionError("this is not the preparations screen")

    def roster(self):
        """Everyone who could fight this battle. The game reorders its units after each change, so unit
        tags are not stable here: a unit is its character."""
        return [u for u in read_units(self.emu, self.names, everyone=True) if u["side"] == "player" and not u["away"]]

    def on_screen(self):
        """The roster in the order an open unit screen lists it (the list is only current while one is open)."""
        count = self.at_menu()[1][0x29]
        pointers = struct.unpack(f"<{count}I", self.emu.read(R.prep["unit_list"], count * 4))
        by_slot = {u["id"]: u for u in self.roster()}
        listed = [by_slot.get((p - R.players) // UNIT_SIZE + 1) for p in pointers]
        if None in listed:
            raise ActionError("the unit list on screen could not be read")
        return listed

    def find_on_screen(self, unit):
        return next(i for i, u in enumerate(self.on_screen()) if u["pid"] == unit["pid"])

    def limit(self):
        return self.at_menu()[1][0x2A]

    def convoy(self):
        words = struct.unpack(f"<{CONVOY_SIZE}H", self.emu.read(R.prep["convoy"], CONVOY_SIZE * 2))
        return [dict(id=w & 0xFF, uses=w >> 8, name=self.names.item(w & 0xFF)) for w in words if w]

    def unit(self, roster, ref):
        hits = [u for u in roster if ref.lower() == u["name"].lower()]
        if len(hits) != 1:
            raise ActionError(f"'{ref}' matches {len(hits)} units on the roster (use the unit's name)")
        return hits[0]

    @staticmethod
    def find_item(items, ref, where):
        """Index of the item called `ref`; 'name(uses)' picks one among several of the same name."""
        m = re.fullmatch(r"(.*?)\s*(?:\((\d+)\))?", ref.strip())
        name, uses = m.group(1).lower(), m.group(2)
        for i, item in enumerate(items):
            if item["name"].lower() == name and (uses is None or item["uses"] == int(uses)):
                return i
        raise ActionError(f"{where} has no {ref}")

    # ------------------------------------------------------------------ driving
    def run(self, frames):
        self.emu.cmd(f"run {frames}")

    def press(self, key, wait=30):
        self.emu.press(key, wait)

    def wait(self, cond, what):
        for _ in range(60):
            if cond():
                self.run(20)
                return
            self.run(10)
        raise ActionError(f"the game did not get to {what}")

    def cursor(self, script, offset, target, columns=1, what="entry"):
        """Move a cursor laid out in `columns` to index `target`, checking the game's own index."""
        for _ in range(150):
            now = self.proc(script)[1][offset]
            if now == target:
                return
            # the last row may be short: go up first, but pick the column before going down
            if now // columns > target // columns:
                key = "UP"
            elif now % columns != target % columns:
                key = "RIGHT" if now % columns < target % columns else "LEFT"
            else:
                key = "DOWN"
            self.press(key, 20)
        raise ActionError(f"could not move the cursor to that {what}")

    def state_of(self, script):
        p = self.proc(script)
        return p and p[0]

    def to_main(self):
        for _ in range(6):
            menu = self.at_menu()
            if menu and menu[0] == MAIN_STATE and self.proc(R.prep["main"]):
                return
            self.press("B", 90)
        raise ActionError("could not get back to the preparations menu")

    def choose_main(self, index):
        self.to_main()
        self.cursor(R.prep["main"], 0x2A, index, what="menu entry")
        self.press("A", 120)

    # ------------------------------------------------------------------ operations
    def deploy(self, add=(), remove=()):
        self.require()
        roster = self.roster()
        changes = [(self.unit(roster, r), False) for r in remove] + [(self.unit(roster, r), True) for r in add]
        if not changes:
            raise ActionError("name units to add or remove")
        self.choose_main(0)
        screen = R.prep["select"]
        self.wait(lambda: self.proc(screen), "the unit selection")
        for u, wanted in changes:
            index = self.find_on_screen(u)
            if self.on_screen()[index]["deployed"] == wanted:
                continue
            self.cursor(screen, 0x2C, index, columns=2, what="unit")
            self.press("A", 40)
            if self.on_screen()[index]["deployed"] != wanted:
                if wanted:
                    raise ActionError(f"{u['name']} could not be added: all {self.limit()} places are taken "
                                      "(remove someone in the same call)")
                raise ActionError(f"{u['name']} has to deploy in this chapter")
        self.to_main()

    def open_convoy(self, ref):
        """From the menu to the convoy screen of one unit. Returns the unit's index in the screen's list."""
        u = self.unit(self.roster(), ref)
        self.choose_main(1)
        items = R.prep["items"]
        self.wait(lambda: self.state_of(items) == CHOOSING, "the item screen")
        index = self.find_on_screen(u)
        self.cursor(items, 0x2A, index, columns=3, what="unit")
        self.press("A", 60)
        self.wait(lambda: self.state_of(items) == SUBMENU, "the item commands")
        self.cursor(items, 0x2E, 4, columns=2, what="command")  # 运输队
        self.press("A", 90)
        self.wait(lambda: self.proc(R.prep["supply"]), "the convoy")
        return index

    def store_or_take(self, taking):
        """Choose 寄存 or 取出 on the convoy screen."""
        supply = R.prep["supply"]
        if self.state_of(supply) in (STORING, TAKING):
            self.press("B", 40)
        for _ in range(4):
            if self.proc(supply)[1][0x33] == int(taking):
                break
            self.press("DOWN" if taking else "UP", 20)
        self.press("A", 60)
        if self.state_of(supply) != (TAKING if taking else STORING):
            raise ActionError("nothing to " + ("take from" if taking else "store in") + " the convoy")

    def items(self, ref, store=(), take=()):
        """Hand `store` from the unit to the convoy, then give it `take` out of the convoy."""
        self.require()
        if not store and not take:
            raise ActionError("name items to store or take")
        index = self.open_convoy(ref)
        unit = lambda: self.on_screen()[index]
        supply = R.prep["supply"]
        if store:
            self.store_or_take(False)
            for name in store:
                have = unit()["items"]
                slot = self.find_item(have, name, unit()["name"])
                if len(self.convoy()) >= CONVOY_SIZE:
                    raise ActionError("the convoy is full")
                self.cursor(supply, 0x31, slot, what="item")
                self.press("A", 60)
                if len(unit()["items"]) != len(have) - 1:
                    raise ActionError(f"{name} was not stored")
        if take:
            room = 5 - len(unit()["items"])
            if len(take) > room:
                raise ActionError(f"{unit()['name']} has room for {room} more item(s), not {len(take)}")
            self.store_or_take(True)
            for name in take:
                have = len(unit()["items"])
                self.take_one(name)
                if len(unit()["items"]) != have + 1:
                    raise ActionError(f"{name} was not taken")
        self.to_main()

    def take_one(self, name):
        convoy = self.convoy()
        item = convoy[self.find_item(convoy, name, "the convoy")]
        kind = self.names.rom.u8(self.names.items + item["id"] * 36 + 7)
        page = kind if kind <= 7 else 8  # sword lance axe bow staff anima light dark, then everything else
        supply = R.prep["supply"]
        for _ in range(10):
            now = self.proc(supply)[1][0x35]
            if now == page:
                break
            self.press("RIGHT" if now < page else "LEFT", 40)
        self.run(20)
        word = item["id"] | item["uses"] << 8
        entries = self.emu.read(R.prep["page_items"], CONVOY_SIZE * 4)
        position = next((i for i in range(CONVOY_SIZE) if struct.unpack_from("<H", entries, i * 4 + 2)[0] == word), None)
        if position is None:
            raise ActionError(f"{name} is not on its convoy page")
        self.cursor(supply, 0x3A + page * 2, position, what="item")  # each page keeps its own cursor
        self.press("A", 60)

    def start(self):
        """Leave the preparations and play up to the first turn."""
        self.require()
        self.to_main()
        self.press("START", 200)
        if self.at_menu():
            raise ActionError("the game did not start the battle")
        from fe import skip_scenes
        skip_scenes(self.game)

    # ------------------------------------------------------------------ report
    def report(self, brief=False):
        roster = self.roster()
        if brief:
            names = lambda on: " ".join(u["name"] for u in roster if u["deployed"] == on) or "-"
            return (f"STATUS: preparations. Deployed {sum(u['deployed'] for u in roster)}/{self.limit()}: {names(True)}"
                    f" | not deployed: {names(False)} (look shows items and the convoy)")
        line = lambda u: (f"  {u['name']} ({u['cls']}) Lv{u['lv']} HP {u['max_hp']} | "
                          + (", ".join(f"{i['name']}({i['uses']})" for i in u["items"]) or "-"))
        inside = [u for u in roster if u["deployed"]]
        outside = [u for u in roster if not u["deployed"]]
        convoy = self.convoy()
        chapter = self.emu.read(R.play_st + 0x0E, 1)[0]
        gold = struct.unpack("<I", self.emu.read(R.play_st + 8, 4))[0]
        out = [f"STATUS: preparations before a battle (chapter index {chapter}), gold {gold}",
               f"Objective: {self.names.objective(chapter)}",
               f"Deployed {len(inside)}/{self.limit()}:"] + [line(u) for u in inside]
        out += [f"Not deployed ({len(outside)}):"] + ([line(u) for u in outside] or ["  -"])
        out.append(f"Convoy ({len(convoy)}/{CONVOY_SIZE}): " + (", ".join(f"{i['name']}({i['uses']})" for i in convoy) or "-"))
        out.append("Change who deploys with prep_deploy, move items with prep_items, fight with prep_start.")
        return "\n".join(out)
