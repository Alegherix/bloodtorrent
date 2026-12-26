"""Virtual mouse and output size for a hidden wlroots session. Run through ./hidden, see README.md."""
import atexit, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from pywayland.client import Display
from proto.wlr_virtual_pointer_unstable_v1 import ZwlrVirtualPointerManagerV1
from proto.wlr_output_management_unstable_v1 import ZwlrOutputManagerV1
from proto.wayland import WlOutput

BUTTONS = {"left": 0x110, "right": 0x111, "middle": 0x112}
STEP_S = 0.012


def connect():
    display = Display()
    display.connect()
    atexit.register(display.disconnect)
    found = {}
    registry = display.get_registry()
    registry.dispatcher["global"] = lambda reg, name, iface, ver: found.__setitem__(iface, (name, ver))
    display.roundtrip()
    return display, registry, found


def bind(registry, found, cls, version):
    name, offered = found[cls.name]
    return registry.bind(name, cls, min(version, offered))


class Mouse:
    def __init__(self):
        self.display, self.registry, found = connect()
        self.size = [0, 0]
        output = bind(self.registry, found, WlOutput, 1)
        output.dispatcher["mode"] = lambda o, flags, w, h, r: self.size.__setitem__(slice(None), [w, h]) if flags & 1 else None
        self.manager = bind(self.registry, found, ZwlrVirtualPointerManagerV1, 1)
        self.pointer = self.manager.create_virtual_pointer(None)
        self.display.roundtrip()
        self.at = None

    def flush(self):
        self.pointer.frame()
        self.display.roundtrip()
        time.sleep(STEP_S)

    def now(self):
        return int(time.monotonic() * 1000) & 0xFFFFFFFF

    def move(self, x, y):
        self.pointer.motion_absolute(self.now(), int(x), int(y), *self.size)
        self.at = (x, y)
        self.flush()

    def button(self, name, state):
        self.pointer.button(self.now(), BUTTONS[name], state)
        self.flush()

    def click(self, name="left"):
        self.button(name, 1)
        time.sleep(0.06)
        self.button(name, 0)

    def glide(self, x, y, steps=30):
        x0, y0 = self.at
        for i in range(1, steps + 1):
            self.move(x0 + (x - x0) * i / steps, y0 + (y - y0) * i / steps)

    def scroll(self, notches):
        for _ in range(abs(notches)):
            direction = 1 if notches > 0 else -1
            self.pointer.axis_source(0)
            self.pointer.axis_discrete(self.now(), 0, 15.0 * direction, direction)
            self.flush()
            time.sleep(0.04)


def run(words):
    mouse = Mouse()
    words = list(words)
    number = lambda: float(words.pop(0))
    while words:
        verb = words.pop(0)
        if verb == "move":
            mouse.move(number(), number())
        elif verb == "glide":
            mouse.glide(number(), number())
        elif verb in ("click", "rightclick", "middleclick"):
            mouse.click({"click": "left", "rightclick": "right", "middleclick": "middle"}[verb])
        elif verb == "double":
            mouse.click()
            time.sleep(0.08)
            mouse.click()
        elif verb in ("down", "up"):
            mouse.button(words.pop(0), 1 if verb == "down" else 0)
        elif verb == "drag":
            button = words.pop(0) if words[0] in BUTTONS else "left"
            mouse.move(number(), number())
            mouse.button(button, 1)
            time.sleep(0.05)
            mouse.glide(number(), number())
            time.sleep(0.05)
            mouse.button(button, 0)
        elif verb == "scroll":
            mouse.scroll(int(number()))
        elif verb == "storm":
            total, per_second = int(number()), number()
            gap = 1 / per_second
            due = time.monotonic()
            for i in range(total):
                if i % 8 == 0:
                    direction = 1 if (i // 6400) % 2 == 0 else -1
                    mouse.pointer.axis_source(0)
                    mouse.pointer.axis_discrete(mouse.now(), 0, 15.0 * direction, direction)
                mouse.pointer.motion_absolute(mouse.now(), int(mouse.at[0] + i % 40), int(mouse.at[1] + i % 30), *mouse.size)
                mouse.pointer.frame()
                mouse.display.flush()
                due += gap
                time.sleep(max(0, due - time.monotonic()))
        elif verb == "wheel":
            total, per_second, flip = int(number()), int(number()), int(number())
            due, step = time.monotonic(), 1000 // per_second
            for i in range(total):
                if i % step == 0:
                    direction = 1 if (i // step // flip) % 2 == 0 else -1
                    mouse.pointer.axis_source(0)
                    mouse.pointer.axis_discrete(mouse.now(), 0, 15.0 * direction, direction)
                mouse.pointer.motion_absolute(mouse.now(), int(mouse.at[0] + i % 40), int(mouse.at[1] + i % 30), *mouse.size)
                mouse.pointer.frame()
                mouse.display.flush()
                due += 0.001
                time.sleep(max(0, due - time.monotonic()))
        elif verb == "sleep":
            time.sleep(number())
        elif verb == "hold":
            try:
                while True:
                    mouse.display.dispatch(block=True)
            except RuntimeError as gone:
                sys.exit(f"compositor is gone: {gone}")
        else:
            sys.exit(f"unknown mouse command: {verb}")


def resize(width, height, scale=1.0):
    display, registry, found = connect()
    manager = bind(registry, found, ZwlrOutputManagerV1, 2)
    state, heads, result = {}, [], []
    manager.dispatcher["head"] = lambda m, head: heads.append(head)
    manager.dispatcher["done"] = lambda m, serial: state.__setitem__("serial", serial)
    display.roundtrip()
    display.roundtrip()
    config = manager.create_configuration(state["serial"])
    for word in ("succeeded", "failed", "cancelled"):
        config.dispatcher[word] = lambda c, word=word: result.append(word)
    head = config.enable_head(heads[0])
    head.set_custom_mode(width, height, 165000)
    head.set_scale(scale)
    config.apply()
    while not result:
        display.dispatch(block=True)
    if result[0] != "succeeded":
        sys.exit(f"resize {result[0]}")


if __name__ == "__main__":
    if sys.argv[1] == "globals":
        connection = connect()
        print("\n".join(sorted(connection[2])))
    elif sys.argv[1] == "resize":
        resize(int(sys.argv[2]), int(sys.argv[3]), *map(float, sys.argv[4:5]))
    else:
        run(sys.argv[1:])
