"""Eight original pixel robots. Two bitmap rows make one terminal row."""

# A = accent, S = shadow, H = highlight, V = visor, E = eye; dots are transparent.
ART = (
    (
        "....H...", "....A...", "..HAAA..", ".HAAAAA.", "AHVVVVAS",
        "ASVEVEAS", ".AVVVVA.", "..SSSS..", ".AAHAAA.", "SAASAAAS",
    ),
    (
        ".H....H.", ".A....A.", ".HAHAAA.", "HAAAAAAS", "AVVVVVVS",
        "AVEVVEVS", "AVVVVVVS", ".SAAAA.S", "..SHAS..", ".SSAAAS.",
    ),
    (
        "..H..H..", "..A..A..", ".HAAAAA.", "HAHHAAAS", "AVVVVVAS",
        "AVEVVEAS", ".AVVVAA.", "..SAA.S.", ".HAAAAA.", "SAS..SAS",
    ),
    (
        "...HH...", "..HAAH..", ".HAAAAS.", "HAAAAAAS", "AVVVVVVS",
        "AVEVVEVS", ".AVVVVS.", "..SAAS..", "...AA...", ".SSHHSS.",
    ),
    (
        ".....H..", "....AA..", ".HAAAAS.", "HAAAAAAS", "AVVVVVVS",
        "AVEEVVVS", "AVVVVVVS", ".SAAAAA.", ".HHAAAS.", ".SA..AS.",
    ),
    (
        "..H.....", ".HAHHH..", ".HAAAAS.", "AHAAAAAS", "AAVVVVSS",
        ".AVEVES.", "..VVVS..", ".SSAAAS.", "SAHAAASS", "SAS..SAS",
    ),
    (
        "...HH...", "...SS...", ".HHAAAA.", "HAAVVAAS", "AAVEEVAS",
        "ASAVVAAS", ".ASAAAS.", ".SSAAAS.", "SAAHHAAS", "..S..S..",
    ),
    (
        ".H....H.", ".AH..HA.", ".HAAAAS.", "HAAAAAAS", "AVVVVVVS",
        "AVEVVEVS", "AVVVVVVS", ".AAVVAA.", "..AHHA..", ".SS..SS.",
    ),
)

# Indexed colors retain the same accent as the sender's chat bubble.
COLORS = (
    (45, 24, 159), (213, 90, 225), (220, 94, 229), (120, 28, 194),
    (209, 124, 223), (111, 61, 189), (159, 31, 195), (183, 91, 225),
)
FACES = ("[•‿•]", "╡◉─◉╞", "⟦▪⌄▪⟧", "‹◆─◆›", "{◌□◌}", "[×⌁×]", "╡⌐■⌐╞", "⟦○▽○⟧")
PORTRAIT_WIDTH = len(ART[0][0])
PORTRAIT_ROWS = len(ART[0]) // 2
RESET = "\x1b[0m"
XTERM_LEVELS = (0, 95, 135, 175, 215, 255)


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


def draw(index, truecolor):
    accent, shadow, highlight = COLORS[index]
    palette = dict(A=accent, S=shadow, H=highlight, V=17, E=231)
    art = ART[index]
    return tuple(
        "".join(pixel_cell(palette.get(top, "."), palette.get(bottom, "."), truecolor)
                for top, bottom in zip(upper, lower))
        for upper, lower in zip(art[::2], art[1::2])
    )
