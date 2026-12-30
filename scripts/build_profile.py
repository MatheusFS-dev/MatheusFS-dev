"""Draw the animated profile images from live GitHub and publication data.

Run `python3 scripts/build_profile.py` from anywhere. It needs only the Python
standard library and a GitHub token in GITHUB_TOKEN (or a logged-in `gh`).

GitHub numbers come from the GraphQL API. The paper list comes from ORCID plus
EXTRA_DOIS, and the paper details come from OpenAlex. OpenAlex's own author page is
not used because it mixes in papers by other people with the same name.

If any request fails the script stops before writing, so the last good images stay.
"""

import datetime
import json
import os
import subprocess
import textwrap
import urllib.parse
import urllib.request
from html import escape
from pathlib import Path

# ---------------------------------------------------------------------------- #
#                                    Config                                    #
# ---------------------------------------------------------------------------- #

LOGIN = "MatheusFS-dev"
ORCID = "0009-0003-3374-3572"
# Papers that are not on the ORCID record yet.
EXTRA_DOIS = ["10.3390/mi15050620"]
# Venues left out of the paper table.
HIDDEN_VENUES = {"SBrT"}
# Short venue names for the charts, matched against the DOI.
VENUES = {
    "lcomm": "IEEE Comm. Letters",
    "access": "IEEE Access",
    "10.3390/s2": "Sensors",
    "10.3390/mi": "Micromachines",
    "wcnps": "WCNPS",
    "imoc": "IMOC",
    "sbrt": "SBrT",
}
# Notebook and HTML bytes are mostly saved outputs, not written code.
HIDDEN_LANGUAGES = {"Jupyter Notebook", "HTML", "CSS"}
TOP_LANGUAGES = 6
TOPICS = [
    "Machine Learning", "Neural Architecture Search", "Computer Vision", "LiDAR", "SDR",
    "Wireless Communications", "FAS and FAMA", "B5G Networks",
]

# ---------------------------------------------------------------------------- #

ROOT = Path(__file__).resolve().parent.parent
ART = json.loads(Path(__file__).with_name("art.json").read_text(encoding="utf-8"))
MONO = "ui-monospace,SFMono-Regular,Menlo,Consolas,'Liberation Mono',monospace"
W = 840


# ------------------------------------ Data ----------------------------------- #


def fetch(url: str, headers: dict | None = None, body: dict | None = None) -> dict:
    """Request a JSON document.

    Args:
        url: Address to request.
        headers: Extra request headers.
        body: JSON body, which makes the request a POST.

    Returns:
        The decoded document.
    """
    data = json.dumps(body).encode() if body else None
    base = {"Accept": "application/json", "User-Agent": "profile-readme-builder"}
    request = urllib.request.Request(url, data, base | (headers or {}))
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def load_github() -> dict:
    """Collect the last year of contributions and the public languages.

    Returns:
        Weeks of (date, count) pairs, totals, streak, and language shares.

    Raises:
        RuntimeError: If GitHub answers with an error.
    """
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        token = subprocess.check_output(["gh", "auth", "token"], text=True).strip()
    query = """query($login:String!){user(login:$login){
      contributionsCollection{contributionCalendar{totalContributions
        weeks{contributionDays{date contributionCount}}}}
      repositories(first:100,ownerAffiliations:OWNER,isFork:false,privacy:PUBLIC){
        totalCount nodes{languages(first:20){edges{size node{name}}}}}}}"""
    answer = fetch(
        "https://api.github.com/graphql",
        {"Authorization": f"Bearer {token}"},
        {"query": query, "variables": {"login": LOGIN}},
    )
    if answer.get("errors"):
        raise RuntimeError(f"GitHub API error: {answer['errors']}")
    user = answer["data"]["user"]
    calendar = user["contributionsCollection"]["contributionCalendar"]
    weeks = [[(d["date"], d["contributionCount"]) for d in w["contributionDays"]] for w in calendar["weeks"]]
    days = [day for week in weeks for day in week]
    longest = run = 0
    for _, count in days:
        run = run + 1 if count else 0
        longest = max(longest, run)
    sizes = {}
    for repo in user["repositories"]["nodes"]:
        for edge in repo["languages"]["edges"]:
            name = edge["node"]["name"]
            if name not in HIDDEN_LANGUAGES:
                sizes[name] = sizes.get(name, 0) + edge["size"]
    total = sum(sizes.values())
    ranked = sorted(sizes.items(), key=lambda item: -item[1])
    languages = [(name, size / total) for name, size in ranked[:TOP_LANGUAGES]]
    rest = 1 - sum(share for _, share in languages)
    if rest > 0.0005:
        languages.append(("Other", rest))
    return {
        "weeks": weeks,
        "total": calendar["totalContributions"],
        "active": sum(1 for _, count in days if count),
        "streak": longest,
        "best": max(days, key=lambda day: day[1]),
        "repos": user["repositories"]["totalCount"],
        "languages": languages,
    }


def load_papers() -> list:
    """Collect the published papers.

    Returns:
        Papers, newest first.

    Raises:
        RuntimeError: If OpenAlex does not know one of the papers.
    """
    record = fetch(f"https://pub.orcid.org/v3.0/{ORCID}/works")
    dois = {doi.lower() for doi in EXTRA_DOIS}
    for group in record["group"]:
        for item in group["external-ids"]["external-id"]:
            if item["external-id-type"] == "doi":
                dois.add(item["external-id-value"].lower())
    query = urllib.parse.urlencode({
        "filter": "doi:" + "|".join(sorted(dois)),
        "select": "doi,title,publication_year,type",
        "per-page": 100,
    })
    if os.environ.get("OPENALEX_API_KEY"):
        query += "&api_key=" + os.environ["OPENALEX_API_KEY"]
    papers = []
    for work in fetch(f"https://api.openalex.org/works?{query}")["results"]:
        doi = work["doi"].replace("https://doi.org/", "")
        papers.append({
            "doi": doi,
            "title": work["title"],
            "year": work["publication_year"],
            "journal": work["type"] in ("article", "review"),
            "venue": next((name for key, name in VENUES.items() if key in doi), "Paper"),
        })
    missing = dois - {paper["doi"] for paper in papers}
    if missing:
        raise RuntimeError(f"OpenAlex has no record of: {', '.join(sorted(missing))}")
    papers = [paper for paper in papers if paper["venue"] not in HIDDEN_VENUES]
    return sorted(papers, key=lambda p: (-p["year"], not p["journal"], p["doi"]))


# ---------------------------------- Drawing ---------------------------------- #


def svg(height: float, label: str, css: str, body: str, width: int = W) -> str:
    """Wrap drawing code in a self-contained SVG document.

    Args:
        height: Canvas height.
        label: Accessible description.
        css: Extra style rules.
        body: SVG elements.
        width: Canvas width.

    Returns:
        The SVG document.
    """
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" '
        f'height="{height}" role="img" aria-label="{escape(label)}"><title>{escape(label)}</title>'
        f"<style>text{{font-family:{MONO}}}{css}"
        "@media(prefers-reduced-motion:reduce){*{animation:none!important}}</style>"
        f"{body}</svg>\n"
    )


def text(x: float, y: float, value: object, size: float, fill: str, extra: str = "") -> str:
    """Draw one line of text.

    Args:
        x: Horizontal position.
        y: Baseline position.
        value: Text to draw.
        size: Font size.
        fill: Text color.
        extra: More attributes.

    Returns:
        The SVG element.
    """
    return f'<text x="{x:g}" y="{y:g}" font-size="{size:g}" fill="{fill}" {extra}>{escape(str(value))}</text>'


def month_labels(weeks: list) -> list:
    """Find the week where each month starts.

    Args:
        weeks: Weeks of (date, count) pairs.

    Returns:
        (week index, short month name) pairs.
    """
    labels = []
    previous = None
    for index, week in enumerate(weeks):
        month = week[0][0][5:7]
        if month != previous and index < len(weeks) - 1:
            if previous is not None or week[0][0][8:] <= "07":
                labels.append((index, datetime.date.fromisoformat(week[0][0]).strftime("%b")))
            previous = month
    return labels


# Alacritty's default colors, used inside the terminal windows.
BLACK = "#181818"
BAR = "#242424"
EDGE = "#3A3A3A"
WHITE = "#D8D8D8"
GRAY = "#8F8F8F"
RED = "#D0605E"
GREEN = "#90A959"
YELLOW = "#F4BF75"
BLUE = "#6A9FB5"
MAGENTA = "#AA759F"
CYAN = "#75B5AA"
# GitHub's dark theme, used for the calendar.
CALENDAR = ["#262C36", "#0E4429", "#006D32", "#26A641", "#39D353"]

CSS = (
    "@keyframes ty{from{transform:translateX(0)}}.ty{animation:ty 1s .2s backwards}"
    "@keyframes cu{50%{opacity:0}}.cu{animation:cu 1.1s steps(1) infinite}"
    "@keyframes li{from{opacity:0}}.li{animation:li .01s backwards}"
)


def window(height: float, title: str) -> str:
    """Draw a Linux terminal window, with its buttons on the right."""
    buttons = f'<g stroke="{WHITE}" stroke-width="1.4" fill="none"><path d="M754 21h10M782 13h9v9h-9zM810 13l9 9M819 13l-9 9"/></g>'
    return (
        f'<rect x=".5" y=".5" width="{W - 1}" height="{height - 1}" rx="8" fill="{BLACK}" stroke="{EDGE}"/>'
        f'<path d="M1 35V9q0-8 8-8H831q8 0 8 8V35z" fill="{BAR}"/>{buttons}'
        + text(420, 23, title, 13, WHITE, 'text-anchor="middle"')
    )


def prompt(command: str) -> str:
    """Draw the two-line shell prompt that types its command."""
    size = len(command) * 9.6
    return (
        text(24, 60, "~", 16, CYAN) + f'<path d="M25 71l6 6.5-6 6.5" fill="none" stroke="{GREEN}" stroke-width="2.6"/>'
        f'<svg x="44" y="65" width="700" height="26">{text(0, 18, command, 16, WHITE, f"textLength={size:.0f}".replace("=", "=" + chr(34)) + chr(34))}'
        f'<g class="ty" style="transform:translateX({size + 4:.0f}px);animation-timing-function:steps({len(command)})">'
        f'<rect width="700" height="26" fill="{BLACK}"/><rect class="cu" y="3" width="9" height="19" fill="{WHITE}"/></g></svg>'
    )


def hero_image() -> str:
    """Draw the fetch-style banner with the ASCII portrait.

    Returns:
        The SVG document.
    """
    frames = ART["portrait"]
    height = 474
    out = [
        f'<defs><linearGradient id="ink" gradientUnits="userSpaceOnUse" x1="0" y1="0" x2="0" y2="900" spreadMethod="repeat">'
        + "".join(f'<stop offset="{i / 5}" stop-color="{c}"/>' for i, c in enumerate([GREEN, CYAN, BLUE, MAGENTA, YELLOW, GREEN]))
        + '<animateTransform attributeName="gradientTransform" type="translate" from="0 0" to="0 900" dur="16s" repeatCount="indefinite"/></linearGradient></defs>',
        window(height, "matheus: ~"), prompt("fastfetch"),
    ]
    # Dark, middle, and bright characters get their own opacity, which adds depth.
    tones = [(".:-", 0.4), ("=+*", 0.7), ("#%@", 1)]
    for index, rows in enumerate(frames):
        layers = []
        for characters, opacity in tones:
            lines = ""
            for r, row in enumerate(rows):
                kept = "".join(c if c in characters else "\u00a0" for c in row).rstrip("\u00a0")
                if kept:
                    lines += f'<text class="li" style="animation-delay:{1.2 + r * 0.03:.2f}s" x="22" y="{112 + r * 8.6:.1f}" textLength="{len(kept) * 4.72:.1f}">{kept}</text>'
            layers.append(f'<g opacity="{opacity}">{lines}</g>')
        out.append(f'<g class="fr f{index}" fill="url(#ink)" font-size="7.87" font-weight="700">{"".join(layers)}</g>')
    left = 396
    out.append(f'<g class="li" style="animation-delay:1.3s">{text(left, 158, "Matheus Ferreira Silva", 26, WHITE, "font-weight=" + chr(34) + "700" + chr(34))}<path d="M{left} 173H816" stroke="{GREEN}" stroke-width="2"/></g>')
    facts = [
        ("role", "Telecom engineer, researcher"),
        ("local", "Brazil"),
    ]
    for index, (key, value) in enumerate(facts):
        y = 205 + index * 27
        out.append(f'<g class="li" style="animation-delay:{1.5 + index * 0.12:.2f}s">' + text(left, y, key, 15, CYAN, 'font-weight="700"') + text(left + 92, y, value, 15, WHITE) + "</g>")
    out.append(f'<g class="li" style="animation-delay:2.2s">{text(left, 273, "topics", 15, CYAN, "font-weight=" + chr(34) + "700" + chr(34))}</g>')
    x, y = left, 288
    colors = [GREEN, YELLOW, BLUE, MAGENTA, CYAN, RED]
    for index, topic in enumerate(TOPICS):
        wide = len(topic) * 8.1 + 20
        if x + wide > 818:
            x, y = left, y + 34
        color = colors[index % len(colors)]
        out.append(
            f'<g class="li" style="animation-delay:{2.4 + index * 0.12:.2f}s"><rect x="{x + 0.5:.1f}" y="{y + 0.5}" width="{wide:.1f}" height="26" rx="4" fill="{color}" fill-opacity=".13" stroke="{color}"/>'
            + text(x + 10, y + 18, topic, 13.5, color, f'textLength="{len(topic) * 8.1:.1f}"') + "</g>"
        )
        x += wide + 8
    css = CSS + (
        "@keyframes fr{0%{opacity:1}33.33%,100%{opacity:0}}.fr{animation:fr .75s steps(1) infinite}"
        ".f1,.f2{opacity:0}.f1{animation-delay:-.5s}.f2{animation-delay:-.25s}"
    )
    return svg(height, "Terminal with an ASCII portrait of Matheus Ferreira Silva and the topics he works on", css, "".join(out))


def code_image(data: dict) -> str:
    """Draw language meters and the contribution calendar.

    Args:
        data: Result of load_github.

    Returns:
        The SVG document.
    """
    out = ["", prompt("git-top --last-year")]
    facts = [(f"{data['total']:,}", "contributions"), (data["active"], "active days"), (data["streak"], "day streak, longest"), (data["repos"], "public repos")]
    for index, (value, label) in enumerate(facts):
        x = 24 + index * 200
        out.append(text(x, 126, value, 28, [GREEN, YELLOW, CYAN, BLUE][index], 'font-weight="700"') + text(x, 148, label, 14, GRAY))
    half = (len(data["languages"]) + 1) // 2
    for index, (name, share) in enumerate(data["languages"]):
        x = 24 + (index // half) * 404
        y = 188 + (index % half) * 26
        blocks = 22
        lit = max(1, round(share * blocks))
        out.append(text(x, y, name, 14, WHITE))
        for b in range(blocks):
            color = "#2C2C2C" if b >= lit else [GREEN, YELLOW, RED][min(2, b * 3 // blocks)]
            delay = f' class="li" style="animation-delay:{1.2 + b * 0.04:.2f}s"' if b < lit else ""
            out.append(f'<rect{delay} x="{x + 86 + b * 10}" y="{y - 12}" width="8" height="14" fill="{color}"/>')
        out.append(text(x + 366, y, f"{share:.1%}", 14, GRAY, 'text-anchor="end"'))
    top = 204 + half * 26
    step = 792 / len(data["weeks"])
    counts = sorted(c for week in data["weeks"] for _, c in week if c)
    limits = [counts[int(len(counts) * q)] for q in (0.25, 0.5, 0.75)] if counts else [1, 2, 3]
    for index, month in month_labels(data["weeks"]):
        out.append(text(24 + index * step, top + 4, month, 13, GRAY))
    for w, week in enumerate(data["weeks"]):
        cells = []
        for date, count in week:
            day = (datetime.date.fromisoformat(date).weekday() + 1) % 7
            level = 0 if not count else 1 + sum(count >= limit for limit in limits)
            cells.append(f'<rect x="{24 + w * step:.1f}" y="{top + 14 + day * 15}" width="{step - 2.4:.1f}" height="12.6" rx="2" fill="{CALENDAR[level]}"/>')
        out.append(f'<g class="sw" style="animation-delay:{w * 0.06:.2f}s">{"".join(cells)}</g>')
    end = top + 141
    out.append(text(24, end, f"busiest day: {data['best'][0]}, {data['best'][1]} contributions", 14, GRAY))
    out.append(text(692, end, "less", 13, GRAY, 'text-anchor="end"') + "".join(f'<rect x="{700 + i * 16}" y="{end - 11}" width="13" height="13" rx="2" fill="{c}"/>' for i, c in enumerate(CALENDAR)) + text(784, end, "more", 13, GRAY))
    height = end + 26
    out[0] = window(height, "git-top")
    css = CSS + "@keyframes sw{0%,10%,100%{filter:none}4%{filter:brightness(1.7)}}.sw{animation:sw 5s linear infinite}"
    return svg(height, f"{data['total']} contributions in the last year and most used languages, in a terminal", css, "".join(out))


def parrot_image() -> str:
    """Draw the parrot typing code on its laptop.

    Returns:
        The SVG document.
    """
    source = [
        [("def ", MAGENTA), ("research", BLUE), ("(idea):", WHITE)],
        [("    while not ", MAGENTA), ("idea.works():", WHITE)],
        [("        idea.train(", WHITE), ("coffee", YELLOW), ("=", WHITE), ("True", RED), (")", WHITE)],
        [("    return ", MAGENTA), ("Paper(idea)", WHITE)],
    ]
    height, typing, pause = 212, 10, 6
    out = [window(height, "research.py")]
    sizes = [len("".join(part for part, _ in line).strip()) for line in source]
    letter = typing / sum(sizes)
    loop = typing + pause
    rules, done = [], 0
    for index, line in enumerate(source):
        y = 84 + index * 28
        out.append(text(38, y, index + 1, 15, "#6B6B6B", 'text-anchor="end"'))
        x = 54.0
        # The editor indents on its own, so typing starts at the first letter.
        size = sizes[index]
        indent = 54 + (len(line[0][0]) - len(line[0][0].lstrip())) * 9
        for part, color in line:
            lead = len(part) - len(part.lstrip())
            out.append(text(x + lead * 9, y, part.strip(), 15, color, f'textLength="{len(part.strip()) * 9}"'))
            x += len(part) * 9
        start, stop = (done * letter + 0.5) / loop * 100, ((done + size) * letter + 0.5) / loop * 100
        done += size
        out.append(
            f'<svg x="{indent}" y="{y - 16}" width="{size * 9 + 12}" height="22"><g class="k{index}" style="transform:translateX({size * 9 + 12}px)">'
            f'<rect width="{size * 9 + 12}" height="22" fill="{BLACK}"/><rect class="c{index}" opacity="0" y="2" width="9" height="18" fill="{WHITE}"/></g></svg>'
        )
        # The cover waits, steps over the line one letter at a time, then leaves.
        gone = f"transform:translateX({size * 9 + 12}px)"
        rules.append(
            f"@keyframes k{index}{{0%,{start:.2f}%{{transform:translateX(0);animation-timing-function:steps({size})}}"
            f"{stop:.2f}%{{transform:translateX({size * 9}px);animation-timing-function:steps(1)}}{stop + 0.4:.2f}%,100%{{{gone}}}}}"
            f".k{index}{{animation:k{index} {loop:.1f}s infinite}}"
            f"@keyframes c{index}{{0%{{opacity:0}}{start:.2f}%{{opacity:1}}{stop + 0.4:.2f}%,100%{{opacity:0}}}}.c{index}{{animation:c{index} {loop:.1f}s steps(1) infinite}}"
        )
    bird = ART["parrot"]
    cell = bird["cell"]
    wide = cell * bird["frames"]
    # The laptop is seen from behind and at an angle, with the emoji's thick outline.
    laptop = (
        '<g stroke="#0A0A0A" stroke-width="3" stroke-linejoin="round"><path fill="#8E96A3" d="M80 128L90 121H140L134 134H82Z"/>'
        '<path fill="#C3CAD4" d="M99 130L111 98Q112 95 115 95H158Q162 95 161 99L148 130Q147 133 144 133H101Q98 133 99 130Z"/></g>'
        '<path fill="none" stroke="#E6EAF0" stroke-width="2" stroke-linecap="round" d="M116 99.500H155"/><circle cx="130" cy="115" r="4" fill="#F4F6F8"/>'
    )
    out.append(
        f'<svg x="586" y="40" width="210" height="164" viewBox="-8 0 174 136"><svg x="-6" y="-12" width="{cell}" height="{cell}" viewBox="0 0 {cell} {cell}">'
        f'<image class="pp" width="{wide}" height="{cell}" href="data:image/png;base64,{bird["image"]}"/></svg>{laptop}</svg>'
    )
    css = "".join(rules) + f"@keyframes pp{{to{{transform:translateX(-{wide}px)}}}}.pp{{animation:pp .714s steps({bird['frames']}) infinite}}"
    return svg(height, "A party parrot with headphones typing on a laptop", css, "".join(out))


def papers_image(papers: list) -> str:
    """Draw the publication table, with each title in full.

    Args:
        papers: Result of load_papers.

    Returns:
        The SVG document.
    """
    left, letters, advance = 330, 62, 7.8
    out = ["", prompt("papers --list")]
    out += [text(x, 118, label, 14, YELLOW, 'font-weight="700"') for x, label in [(24, "year"), (78, "venue"), (234, "kind"), (left, "title")]]
    out.append(f'<path d="M24 128H816" stroke="{EDGE}"/>')
    y = 153
    for index, paper in enumerate(papers):
        lines = textwrap.wrap(paper["title"], letters)
        out.append(
            f'<g class="fade" style="animation-delay:{1.2 + index * 0.12:.2f}s">' + text(24, y, paper["year"], 13, GRAY) + text(78, y, paper["venue"], 13, WHITE)
            + text(234, y, "journal" if paper["journal"] else "conference", 13, BLUE if paper["journal"] else GREEN)
            + "".join(text(left, y + row * 18, line, 13, WHITE, f'textLength="{len(line) * advance:.1f}"') for row, line in enumerate(lines)) + "</g>"
        )
        y += len(lines) * 18 + 14
    height = y - 2
    out[0] = window(height, "some selected papers")
    listing = " ".join(f"{p['title']}, {p['venue']} {p['year']}." for p in papers)
    css = CSS + "@keyframes fade{from{opacity:0}}.fade{animation:fade .8s ease-out backwards}"
    return svg(height, f"Some selected papers. {listing}", css, "".join(out))


def linkedin_image() -> str:
    """Draw the compact LinkedIn card.

    Returns:
        The SVG document.
    """
    icon = (
        f'<g transform="translate(20 16)"><rect width="28" height="28" rx="4" fill="{BLUE}"/><g fill="{BLACK}"><circle cx="7.6" cy="7.6" r="2.3"/>'
        '<path d="M5.6 11.5h4V23h-4zM12 11.5h3.8v1.6c.7-1.1 2-1.9 3.6-1.9 3 0 4.1 1.9 4.1 5V23h-4v-6c0-1.6-.4-2.6-1.7-2.6s-1.9 1-1.9 2.6v6H12z"/></g></g>'
    )
    border = 'x="1" y="1" width="338" height="58" rx="8"'
    body = (
        f'<rect {border} fill="{BLACK}" stroke="{EDGE}" stroke-width="1.5"/><rect class="gl" {border} fill="none" stroke="{BLUE}" stroke-width="1.5" opacity=".35"/>{icon}'
        + text(64, 36, "More on my LinkedIn", 17, WHITE, 'textLength="193.8"')
        + f'<path class="ar" d="M286 30h24M302 22l8 8-8 8" fill="none" stroke="{BLUE}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>'
    )
    css = (
        "@keyframes gl{0%,100%{opacity:.1}50%{opacity:.7}}.gl{animation:gl 6s ease-in-out infinite}"
        "@keyframes ar{50%{transform:translateX(4px)}}.ar{animation:ar 3s ease-in-out infinite}"
    )
    return svg(60, "More on my LinkedIn", css, body, 340)


# ----------------------------------- Main ------------------------------------ #


def main() -> None:
    """Load the data, draw every image, then write them."""
    print("Loading GitHub activity")
    code = load_github()
    print(f"  {code['total']} contributions, {code['repos']} repositories")
    print("Loading publications")
    papers = load_papers()
    print(f"  {len(papers)} papers")
    print("Drawing")
    images = {
        "hero.svg": hero_image(),
        "code.svg": code_image(code),
        "parrot.svg": parrot_image(),
        "papers.svg": papers_image(papers),
        "linkedin.svg": linkedin_image(),
    }
    target = ROOT / "assets"
    target.mkdir(exist_ok=True)
    for name, document in images.items():
        (target / name).write_text(document, encoding="utf-8")
        print(f"  assets/{name} ({len(document) // 1024} KB)")


if __name__ == "__main__":
    main()
