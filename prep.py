"""The preparations screen (出击准备) before a battle: who deploys, and moving items to and from the convoy.

Like the rest of the tool it only presses keys; memory is read to know where the cursor is and to check that
each step did what it should. The screen addresses are known for FE8J-based ROMs only.
"""
import os
import re
import struct

from actions import ActionError
from fe import read_units, tower_floors
from versions import R

UNIT_SIZE = 0x48
MAIN_STATE = 13            # AtMenu on its own five entries
CHOOSING, SUBMENU = 12, 28  # item screen: picking a unit / its six commands
TAKING, STORING = 15, 22    # convoy screen
CONVOY_SIZE = 100
MAP_VIEW, MAP_PICKED, MAP_MENU = 55, 89, 44  # the cursor process on the map before a battle
SHOP_CHOICE, SHOP_BUY, SHOP_SELL = 11, 18, 29
USE_PICK, USE_CONFIRM = 8, 11
SRAM, SRAM_SIZE = 0x0E000000, 0x8000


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
        return self.proc(R.prep["at"])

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
        for _ in range(12):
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

    def open_command(self, ref, command):
        """From the menu to one of a unit's item commands. Returns the unit's index in the screen's list."""
        u = self.unit(self.roster(), ref)
        self.choose_main(1)
        items = R.prep["items"]
        self.wait(lambda: self.state_of(items) == CHOOSING, "the item screen")
        index = self.find_on_screen(u)
        self.cursor(items, 0x2A, index, columns=3, what="unit")
        self.press("A", 60)
        self.wait(lambda: self.state_of(items) == SUBMENU, "the item commands")
        self.cursor(items, 0x2E, command, columns=2, what="command")  # 交换 列表 / 使用 全寄存 / 运输队 武器店
        self.press("A", 90)
        return index

    def open_convoy(self, ref):
        index = self.open_command(ref, 4)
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

    # ------------------------------------------------------------------ armory
    def gold(self):
        return struct.unpack("<I", self.emu.read(R.play_st + 8, 4))[0]

    def price(self, iid, uses, selling):
        """What the armory before a battle pays or asks: it charges half again as much as a village shop."""
        entry = self.names.items + iid * 36
        worth = self.names.rom.u16(entry + 26) * uses
        return worth // 2 if selling else worth * 3 // 2

    def stock(self):
        data = self.proc(R.prep["shop"])[1]
        words = struct.unpack_from("<20H", data, 0x30)
        end = words.index(0) if 0 in words else len(words)
        return [dict(id=w & 0xFF, uses=w >> 8, name=self.names.item(w & 0xFF),
                     price=self.price(w & 0xFF, w >> 8, False)) for w in words[:end]]

    def shop_list(self, buying):
        shop = R.prep["shop"]
        for _ in range(5):
            if self.state_of(shop) == SHOP_CHOICE:
                break
            self.press("B", 90)
        self.press("LEFT" if buying else "RIGHT", 30)
        if self.proc(shop)[1][0x60] != (0 if buying else 1):
            raise ActionError("could not choose between buying and selling")
        self.press("A", 120)
        if self.state_of(shop) != (SHOP_BUY if buying else SHOP_SELL):
            raise ActionError("the armory did not open its " + ("goods" if buying else "selling list"))

    def shop(self, ref=None, buy=(), sell=()):
        """Sell `sell` from the unit, then buy `buy` for it. Returns text: what happened and what is for sale."""
        self.require()
        ref = ref or self.roster()[0]["name"]
        index = self.open_command(ref, 5)
        shop = R.prep["shop"]
        self.wait(lambda: self.state_of(shop) == SHOP_CHOICE, "the armory (this chapter may not have one)")
        self.press("A", 120)  # past the greeting
        unit = lambda: self.on_screen()[index]
        stock, before = self.stock(), self.gold()
        done = []
        if sell:
            self.shop_list(False)
            for name in sell:
                have = unit()["items"]
                slot = self.find_item(have, name, unit()["name"])
                locked = self.names.rom.u8(self.names.items + have[slot]["id"] * 36 + 8) & 0x10  # "cannot be sold"
                if locked or not self.price(have[slot]["id"], have[slot]["uses"], True):
                    raise ActionError(f"{name} cannot be sold")
                gold = self.gold()
                self.cursor(shop, 0x5C, slot, what="item")
                self.press("A", 90)
                self.press("A", 150)  # "是"
                if len(unit()["items"]) != len(have) - 1:
                    raise ActionError(f"{name} was not sold")
                done.append(f"sold {name} for {self.gold() - gold}")
        if buy:
            self.shop_list(True)
            for name in buy:
                slot = self.find_item(stock, name, "the armory")
                item, gold, carried = stock[slot], self.gold(), len(unit()["items"])
                if item["price"] > gold:
                    raise ActionError(f"{name} costs {item['price']}, only {gold} gold left")
                if carried >= 5 and len(self.convoy()) >= CONVOY_SIZE:
                    raise ActionError("no room: the unit's items and the convoy are full")
                self.cursor(shop, 0x5C, slot, what="item")
                self.press("A", 90)
                self.press("A", 150)  # "是"
                for _ in range(6):  # with five items carried the game offers to send it to the convoy
                    if self.state_of(shop) == SHOP_BUY:
                        break
                    self.press("A", 120)
                if self.gold() >= gold:
                    raise ActionError(f"{name} was not bought")
                where = "to the convoy" if carried >= 5 else f"for {unit()['name']}"
                done.append(f"bought {name} {where} for {gold - self.gold()}")
        self.to_main()
        out = [f"{'; '.join(done)} (gold {before} -> {self.gold()})"] if done else []
        out.append("Armory: " + ", ".join(f"{i['name']}({i['uses']}) {i['price']}" for i in stock))
        return "\n".join(out)

    # ------------------------------------------------------------------ using an item
    def classes(self, unit):
        """The classes this unit's promotion offers, in the menu's order, and a way to name the current one."""
        rom = self.names.rom
        address = self.emu.u32(R.players + (unit["id"] - 1) * UNIT_SIZE + 4)
        first = address - unit["class_id"] * 0x54
        table = rom.p32(R.promo_table)
        ids = [rom.u8(table + 2 * unit["class_id"] + k) for k in (0, 1)]
        return [self.names.rom_name(first + i * 0x54) for i in ids if i]

    def use(self, ref, item, to=None):
        """Use a stat booster or promotion item from the unit's own items."""
        self.require()
        index = self.open_command(ref, 2)
        screen, items = R.prep["use"], R.prep["items"]
        try:
            self.wait(lambda: self.state_of(screen) == USE_PICK, "the unit's items")
        except ActionError:
            raise ActionError(f"{ref} carries nothing that can be used here (the game disables 使用)") from None
        unit = lambda: self.on_screen()[index]
        before = unit()
        have = before["items"]
        slot = self.find_item(have, item, before["name"])
        choices = self.classes(before)
        self.cursor(screen, 0x30, slot, what="item")
        self.press("A", 90)
        if self.state_of(screen) != USE_CONFIRM:
            raise ActionError(f"{before['name']} cannot use {item} now")
        self.press("LEFT", 30)  # the cursor starts on 否
        self.press("A", 200)
        promoted = False
        for _ in range(8):
            if self.proc(R.prep["branch"]) and self.game.menu():
                if not to:
                    raise ActionError(f"choose the new class with `to`: {' or '.join(choices)}")
                if to not in choices:
                    raise ActionError(f"{before['name']} can become {' or '.join(choices)}, not {to}")
                for _ in range(4):
                    if self.game.menu()[2] == choices.index(to):
                        break
                    self.press("DOWN", 40)
                self.press("A", 60)
                self.press("A", 200)  # 确定
                promoted = True
                break
            if self.state_of(screen) == USE_PICK:
                break
            self.run(60)
        if promoted:
            for _ in range(60):  # the class change is shown, then the item commands come back
                if self.state_of(items) == SUBMENU:
                    break
                self.run(60)
        now = unit()
        if now["items"] == have:
            raise ActionError(f"{item} was not used")
        self.to_main()
        names = dict(max_hp="HP", str="Str", skl="Skl", spd="Spd", deff="Def", res="Res", lck="Lck",
                     con="Con", move="Mov", lv="Lv")
        changed = [f"{label} {before[k]}->{now[k]}" for k, label in names.items()
                   if k in now and before[k] != now[k]]
        if before["cls"] != now["cls"]:
            changed.insert(0, f"{before['cls']} -> {now['cls']}")
        return f"{now['name']} used {item}: " + (", ".join(changed) or "done")

    # ------------------------------------------------------------------ the map
    def map(self):
        from fe import read_state, render
        self.require()
        s = read_state(self.emu, self.names)
        lines = render(s, stats=True, names=self.names).split("\n")
        lines = [l for l in lines[1:] if not l.startswith("(turn 0")]
        threats = self.game.threats(s)
        reach = []
        for u in s["units"]:
            if u["side"] == "player":
                near = [tag for tag, hit in threats.items() if (u["x"], u["y"]) in hit]
                if near:
                    reach.append(f"  {u['name']} @({u['x']},{u['y']}): {' '.join(near)}")
        out = [f"Map before the battle | {s['width']}x{s['height']}{' | fog' if s['fog'] else ''}"] + lines
        out.append("Enemies that reach a unit where it stands now:" if reach else
                   "No enemy reaches any unit where it stands now.")
        return "\n".join(out + reach)

    def swap(self, ref, x, y):
        """Move a unit to another starting tile (trading places with whoever stands there)."""
        self.require()
        u = self.unit(self.roster(), ref)
        if not u["deployed"]:
            raise ActionError(f"{u['name']} is not deployed")
        where = lambda: next((v["x"], v["y"]) for v in self.roster() if v["pid"] == u["pid"])
        if where() == (x, y):
            return f"{u['name']} is already at ({x},{y})"
        other = next((v["name"] for v in self.roster() if v["deployed"] and (v["x"], v["y"]) == (x, y)), None)
        start, cursor = where(), R.prep["map"]
        self.choose_main(3)
        self.wait(lambda: self.state_of(cursor) == MAP_MENU, "the map")
        self.cursor(R.prep["main"], 0x2A, 1, what="menu entry")  # 交换位置
        self.press("A", 90)
        self.wait(lambda: self.state_of(cursor) == MAP_VIEW, "the position change")
        self.game.goto(*start)
        self.press("A", 60)
        if self.state_of(cursor) != MAP_PICKED:
            raise ActionError(f"the position of {u['name']} is fixed in this chapter")
        self.game.goto(x, y)
        self.press("A", 90)
        if where() != (x, y):
            raise ActionError(f"({x},{y}) is not a tile {u['name']} can start on")
        self.to_main()
        return f"{u['name']} {start} -> ({x},{y})" + (f", {other} took the old tile" if other else "")

    # ------------------------------------------------------------------ record
    def record(self, slot, path=None):
        """Write a record into the cartridge save, and optionally copy the whole save out to a .sav file."""
        self.require()
        if slot not in (1, 2, 3):
            raise ActionError("slot must be 1, 2 or 3")
        if path and os.path.exists(path):
            raise ActionError(f"{path} already exists; give a new file name")
        before = self.emu.read(SRAM, SRAM_SIZE)
        self.choose_main(4)
        screen = R.prep["record"]
        self.wait(lambda: self.proc(screen), "the record list")
        for _ in range(4):
            now = self.proc(screen)[1][0x2C]
            if now == slot - 1:
                break
            self.press("DOWN" if now < slot - 1 else "UP", 30)
        if self.proc(screen)[1][0x2C] != slot - 1:
            raise ActionError(f"could not select slot {slot}")
        for _ in range(4):
            self.press("A", 150)  # the slot, then "记录"
            menu = self.at_menu()
            if not self.proc(screen) and menu and menu[0] == MAIN_STATE:
                break
        data = self.emu.read(SRAM, SRAM_SIZE)
        if data == before:
            raise ActionError("nothing was recorded")
        self.to_main()
        out = f"recorded in slot {slot}"
        if path:
            with open(path, "wb") as f:
                f.write(data)
            out += f"; cartridge save written to {os.path.abspath(path)}"
        return out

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
        out = [f"STATUS: preparations before a battle ({self.names.chapter_label(chapter)}), gold {gold}",
               f"Objective: {self.names.objective(chapter)}",
               *([f"Tower floors open: {tower_floors(self.emu)} of 8 (more open as the story advances)"]
                 if 36 <= chapter <= 43 else []),
               f"Deployed {len(inside)}/{self.limit()}:"] + [line(u) for u in inside]
        fallen = [u["name"] for u in read_units(self.emu, self.names, dead=True)]
        if fallen:
            out.append("Fallen: " + ", ".join(fallen))
        out += [f"Not deployed ({len(outside)}):"] + ([line(u) for u in outside] or ["  -"])
        out.append(f"Convoy ({len(convoy)}/{CONVOY_SIZE}): " + (", ".join(f"{i['name']}({i['uses']})" for i in convoy) or "-"))
        out.append("Commands: prep_map (see the field), prep_swap, prep_deploy, prep_items, prep_shop, prep_use, "
                   "prep_save, prep_start.")
        return "\n".join(out)
