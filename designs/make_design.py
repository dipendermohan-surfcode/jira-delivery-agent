"""Renders the privacy-policy design mockups. Run: python designs/make_design.py"""
from PIL import Image, ImageDraw, ImageFont
from pathlib import Path

CANDIDATES = [
    "/usr/share/fonts/truetype/liberation2/LiberationSans-%s.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-%s.ttf",
    "C:/Windows/Fonts/%s",
]
WIN = {"Regular": "segoeui.ttf", "Bold": "segoeuib.ttf"}


def font(style, size):
    for pattern in CANDIDATES:
        name = WIN.get(style, style) if "Windows" in pattern else style
        try:
            return ImageFont.truetype(pattern % name, size)
        except OSError:
            continue
    return ImageFont.load_default()


INK, INK_SOFT = (22, 25, 29), (74, 80, 89)
PAPER, PAPER_SFT = (255, 255, 255), (244, 246, 248)
ACCENT, LINE = (21, 96, 122), (216, 221, 227)

PRIVACY = {
    "slug": "privacy-policy",
    "nav_current": "Privacy",
    "title": "Privacy policy",
    "intro": "This policy explains what information this site collects, why it is collected, "
             "and what you can do about it. It applies to this website only.",
    "callout": ("Prefer the form?", "Use the contact page — it reaches the same inbox."),
    "sections": [
        ("What we collect",
         "We keep collection to the minimum needed to run the site:",
         ["Contact form submissions: your name, email address and message.",
          "Basic analytics: pages visited and approximate region, with no cookies set.",
          "Server logs: IP address and browser type, kept for 30 days."]),
        ("How we use it",
         "Contact form submissions are used to reply to you and nothing else. Analytics are "
         "used to understand which pages are worth keeping. We do not sell your data, and we "
         "do not share it with advertisers.", []),
        ("Cookies",
         "This site sets no tracking cookies. If that changes, this page will say so before "
         "it happens.", []),
        ("Your rights",
         "You can ask us what data we hold about you, ask for it to be corrected, or ask for "
         "it to be deleted. We respond within 30 days.", []),
        ("Contact us",
         "Questions about this policy go to privacy@deepplayground.example, or through the "
         "contact page. Either reaches the same inbox.", []),
    ],
}

TERMS = {
    "slug": "terms",
    "nav_current": "Terms",
    "title": "Terms of service",
    "intro": "These terms cover how this website may be used. By browsing it you accept them. "
             "They are deliberately short.",
    "callout": ("Questions first?", "Ask through the contact page before you assume."),
    "sections": [
        ("Using this site",
         "The site is provided for general information and anyone is welcome to read it. "
         "Please do not attempt to disrupt it, overload it, or access parts of it that are "
         "not published.", []),
        ("Your content",
         "Anything you send through the contact form stays yours. It is used only to reply "
         "to you, and it is not published, sold or passed on.", []),
        ("Our content",
         "The text, design and code on this site belong to deepplayground. Quote a sentence "
         "and link back if it is useful to you, but please ask before republishing a page "
         "wholesale.", []),
        ("No warranty",
         "The site is provided as is. It may contain mistakes, and it may be unavailable "
         "without notice. Nothing here is professional advice.", []),
        ("Changes to these terms",
         "These terms may change. The date at the top of this page shows when they last did, "
         "and the current version is always the one published here.", []),
        ("Contact",
         "Questions about these terms go to terms@deepplayground.example, or through the "
         "contact page.", []),
    ],
}

def render(spec, width, path, *, pad, content_w, title_size, h2_size, body_size, stacked_nav):
    img = Image.new("RGB", (width, 3000), PAPER)
    d = ImageDraw.Draw(img)
    cx = pad if stacked_nav else (width - content_w) // 2
    nav = ["Home", "About", "Contact", "Privacy", "Terms"]

    # header
    if stacked_nav:
        d.text((pad, 24), "deepplayground", font=font("Bold", 20), fill=INK)
        x, ny = pad, 64
        for label in nav:
            f = font("Regular", 15)
            current = label == spec["nav_current"]
            d.text((x, ny), label, font=f, fill=INK if current else ACCENT)
            w = d.textlength(label, font=f)
            if current:
                d.line([(x, ny + 22), (x + w, ny + 22)], fill=ACCENT, width=2)
            x += w + 20
        head_h = 104
    else:
        d.text((pad, 30), "deepplayground", font=font("Bold", 22), fill=INK)
        x = width - pad
        for label in reversed(nav):
            f = font("Regular", 17)
            w = d.textlength(label, font=f)
            x -= w
            current = label == spec["nav_current"]
            d.text((x, 34), label, font=f, fill=INK if current else ACCENT)
            if current:
                d.line([(x, 60), (x + w, 60)], fill=ACCENT, width=2)
            x -= 32
        head_h = 84
    d.line([(0, head_h), (width, head_h)], fill=LINE, width=1)

    y = head_h + (40 if stacked_nav else 66)

    def wrap(text, f, max_w, indent=0):
        lines, line = [], ""
        for word in text.split():
            trial = (line + " " + word).strip()
            if d.textlength(trial, font=f) > max_w - indent and line:
                lines.append(line)
                line = word
            else:
                line = trial
        if line:
            lines.append(line)
        return lines

    def para(text, size=None, colour=INK_SOFT):
        nonlocal y
        f = font("Regular", size or body_size)
        gap = (size or body_size) + 10
        for line in wrap(text, f, content_w):
            d.text((cx, y), line, font=f, fill=colour)
            y += gap
        y += 6

    d.text((cx, y), spec["title"], font=font("Bold", title_size), fill=INK)
    y += title_size + 24
    d.text((cx, y), "Last updated 16 December 2026",
           font=font("Regular", body_size - 1), fill=INK_SOFT)
    y += body_size + 26
    para(spec["intro"])

    for title, body, items in spec["sections"]:
        y += 20
        d.text((cx, y), title, font=font("Bold", h2_size), fill=INK)
        y += h2_size + 18
        para(body)
        if items:
            f = font("Regular", body_size)
            for item in items:
                d.ellipse([cx + 3, y + 8, cx + 10, y + 15], fill=ACCENT)
                for i, line in enumerate(wrap(item, f, content_w, indent=24)):
                    d.text((cx + 24, y), line, font=f, fill=INK_SOFT)
                    y += body_size + 9
                y += 6

    y += 12
    box_h = 86 if not stacked_nav else 96
    d.rounded_rectangle([cx, y, cx + content_w, y + box_h], radius=10,
                        fill=PAPER_SFT, outline=LINE)
    d.text((cx + 20, y + 20), spec["callout"][0], font=font("Bold", body_size), fill=INK)
    for i, line in enumerate(wrap(spec["callout"][1],
                                  font("Regular", body_size - 1), content_w - 44)):
        d.text((cx + 20, y + 46 + i * (body_size + 6)),
               line, font=font("Regular", body_size - 1), fill=INK_SOFT)
    y += box_h + 48

    d.line([(0, y), (width, y)], fill=LINE, width=1)
    d.text((pad, y + 22), "© 2026 deepplayground. All rights reserved.",
           font=font("Regular", 14), fill=INK_SOFT)
    y += 70

    img.crop((0, 0, width, y)).save(path)
    print(f"{path}  {width}x{y}")


out = Path(__file__).parent

for spec in (PRIVACY, TERMS):
    render(spec, 1440, out / f"{spec['slug']}-desktop.png", pad=64, content_w=760,
           title_size=46, h2_size=26, body_size=18, stacked_nav=False)
    render(spec, 375, out / f"{spec['slug']}-mobile.png", pad=16, content_w=343,
           title_size=30, h2_size=21, body_size=16, stacked_nav=True)
