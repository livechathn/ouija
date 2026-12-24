"""Original pixel portraits for the room. Two bitmap rows make one terminal row."""

from dataclasses import dataclass
from typing import Tuple


@dataclass(frozen=True)
class Portrait:
    face: str
    palette: Tuple[int, ...]
    bitmap: Tuple[str, ...]

    @property
    def accent(self):
        return self.palette[0]


# A = accent, S = shade, H = highlight, K = hair, D = deep shadow, P = skin,
# L = lit skin, E = eye, G = metal or gems. Dots leave the terminal background clear.
SPIRITS = {
    "damon": Portrait("‹☾›", (111, 24, 153, 94, 58, 180, 223, 81, 221), (
        "....KKKK..",
        "..KKGGKKK.",
        ".KKKLLLLK.",
        ".KKLPPPPK.",
        ".KPEPPEPK.",
        ".KPLLPPLK.",
        "..KPGPKK..",
        "...KKKK...",
        "..SAHAAS..",
        ".SAHHAASS.",
    )),
    "turing": Portrait("‹⌗›", (146, 60, 189, 250, 238, 180, 223, 117, 255), (
        "...GKKK...",
        "..GGKKKK..",
        ".KGKLLLK..",
        ".KLPPPPK..",
        ".DKEDKED..",
        ".PLPPPPL..",
        "..PPGPL...",
        "...KKK....",
        "..ASGSAA..",
        ".SAAHHAAS.",
    )),
    "feynman": Portrait("‹☼›", (215, 130, 229, 94, 52, 180, 223, 231, 220), (
        "..G.......",
        ".GG.KKK...",
        "..GKKKKKK.",
        "....KLLLK.",
        "...KPPPPK.",
        "...PDPDEP.",
        "...PPPPL..",
        "....LGL...",
        ".K.SHGHA..",
        ".G.SASHAH.",
    )),
    "ada": Portrait("‹◇›", (213, 90, 225, 95, 53, 181, 224, 231, 221), (
        "...KGK....",
        "..KKHKK...",
        "..KLLLKK..",
        ".KKPPPKKK.",
        ".KLDPDLPK.",
        ".KKLPLKKK.",
        "..GPPP.G..",
        "...HGH....",
        "..HAAAH...",
        ".SASASAS..",
    )),
    "medusa": Portrait("‹∿›", (84, 29, 157, 35, 22, 114, 193, 226, 222), (
        "H..K..H..H",
        "KKKA.GKKKA",
        ".KHKKKAKK.",
        "K.KLLLKK.K",
        "K.KPLEKK.K",
        ".SKELPKS..",
        "..KPDPK.K.",
        ".K.LGL.HK.",
        ".KAAGAKK..",
        "..ASHSAS..",
    )),
}

FALLBACK = Portrait("‹·›", (147, 60, 189, 99, 17, 183, 225, 231, 141), (
    ".....H....",
    "....HAH...",
    "...HAASH..",
    "..HAADDHS.",
    "..HAEEDHS.",
    "..HADDHHS.",
    ".HAHHAHH..",
    ".HAASASS..",
    ".ASHHAAH..",
    "..H..HA...",
))

PORTRAIT_WIDTH = len(FALLBACK.bitmap[0])
PORTRAIT_ROWS = len(FALLBACK.bitmap) // 2
RESET = "\x1b[0m"
XTERM_LEVELS = (0, 95, 135, 175, 215, 255)


def for_agent(agent_id):
    return SPIRITS.get(agent_id, FALLBACK)


def color_code(index, background=False, truecolor=False):
    channel = 48 if background else 38
    if not truecolor:
        return f"{channel};5;{index}"
    red, remainder = divmod(index - 16, 36)
    green, blue = divmod(remainder, 6)
    r, g, b = (XTERM_LEVELS[level] for level in (red, green, blue))
    return f"{channel};2;{r};{g};{b}"


def pixel_cell(top, bottom, truecolor):
    if top == bottom == ".":
        return " "
    if top == bottom:
        glyph, foreground, background = "█", top, None
    elif bottom == ".":
        glyph, foreground, background = "▀", top, None
    elif top == ".":
        glyph, foreground, background = "▄", bottom, None
    else:
        glyph, foreground, background = "▀", top, bottom
    codes = [color_code(foreground, truecolor=truecolor)]
    if background is not None:
        codes.append(color_code(background, background=True, truecolor=truecolor))
    return "\x1b[" + ";".join(codes) + "m" + glyph + RESET


def draw(portrait, truecolor):
    palette = dict(zip("ASHKDPLEG", portrait.palette))
    art = portrait.bitmap
    return tuple(
        "".join(pixel_cell(palette.get(top, "."), palette.get(bottom, "."), truecolor)
                for top, bottom in zip(upper, lower))
        for upper, lower in zip(art[::2], art[1::2])
    )
