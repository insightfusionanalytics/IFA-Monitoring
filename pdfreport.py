"""PDF downloads for the dashboard (24 Dec): daily report, team summary, checks list and per-check summary.
Built with fpdf2 (Ubuntu package python3-fpdf) and the DejaVu fonts, so every name and symbol prints.
The pages pass their data in; this module only lays it out."""
import os
from datetime import datetime
from fpdf import FPDF
from fpdf.fonts import FontFace

FONT_DIR = "/usr/share/fonts/truetype/dejavu"
INK, MUT, LINE = (20, 20, 43), (110, 112, 130), (226, 228, 236)
BRAND, RED, AMBER, GREEN = (79, 53, 201), (196, 38, 38), (180, 83, 9), (21, 128, 61)
SOFT = (246, 246, 251)


def _s(t, n=None):
    t = " ".join(str(t if t is not None else "").split())
    t = t.replace("\u202a", "").replace("\u202c", "").replace("\u2011", "-")
    return t if not n or len(t) <= n else t[:n - 1] + "…"


class Doc(FPDF):
    def __init__(self, title, sub, landscape=False):
        super().__init__(orientation="L" if landscape else "P", unit="mm", format="A4")
        self.t, self.sub = title, sub
        self.add_font("dv", "", os.path.join(FONT_DIR, "DejaVuSans.ttf"))
        self.add_font("dv", "B", os.path.join(FONT_DIR, "DejaVuSans-Bold.ttf"))
        self.set_auto_page_break(True, margin=16)
        self.set_margins(14, 14, 14)
        self.alias_nb_pages()
        self.add_page()

    def header(self):
        self.set_fill_color(*BRAND); self.rect(0, 0, self.w, 3, "F")
        self.set_y(8)
        self.set_font("dv", "B", 8); self.set_text_color(*BRAND)
        self.cell(0, 4, "IFA MONITORING", new_x="LMARGIN", new_y="NEXT")
        if self.page_no() == 1:
            self.set_font("dv", "B", 18); self.set_text_color(*INK)
            self.cell(0, 9, self.t, new_x="LMARGIN", new_y="NEXT")
            self.set_font("dv", "", 9); self.set_text_color(*MUT)
            self.multi_cell(0, 4.5, self.sub, new_x="LMARGIN", new_y="NEXT")
            self.ln(3)
        else:
            self.set_font("dv", "", 8); self.set_text_color(*MUT)
            self.cell(0, 4, self.t, new_x="LMARGIN", new_y="NEXT"); self.ln(2)

    def footer(self):
        self.set_y(-11); self.set_font("dv", "", 7.5); self.set_text_color(*MUT)
        self.cell(0, 4, "monitoring.insightfusionanalytics.com  ·  read only, made by the monitor", align="L")
        self.cell(0, 4, f"Page {self.page_no()} of {{nb}}", align="R")

    def kpis(self, items):
        """Number boxes: [(value, label, colour)]."""
        n = len(items); gap = 3
        w = (self.epw - gap * (n - 1)) / n
        y = self.get_y(); x = self.l_margin
        for v, lab, col in items:
            self.set_draw_color(*LINE); self.set_fill_color(255, 255, 255)
            self.rect(x, y, w, 18, "DF", round_corners=True, corner_radius=2)
            self.set_xy(x + 3, y + 2.5); self.set_font("dv", "B", 15); self.set_text_color(*(col or INK))
            self.cell(w - 6, 7, str(v))
            self.set_xy(x + 3, y + 10.5); self.set_font("dv", "", 7.5); self.set_text_color(*MUT)
            self.cell(w - 6, 4, _s(lab, 40).upper())
            x += w + gap
        self.set_xy(self.l_margin, y + 22)

    def h2(self, text, right=""):
        if self.get_y() > self.h - 40: self.add_page()
        self.ln(2)
        self.set_font("dv", "B", 11.5); self.set_text_color(*INK)
        self.cell(self.epw - 50 if right else 0, 7, _s(text))
        if right:
            self.set_font("dv", "", 8.5); self.set_text_color(*MUT); self.cell(50, 7, right, align="R")
        self.ln(7)
        self.set_draw_color(*LINE); self.line(self.l_margin, self.get_y(), self.l_margin + self.epw, self.get_y()); self.ln(1.5)

    def note(self, text, col=None):
        self.set_font("dv", "", 8.5); self.set_text_color(*(col or MUT))
        self.multi_cell(0, 4.3, _s(text), new_x="LMARGIN", new_y="NEXT"); self.ln(1)

    def tbl(self, head, rows, widths, align=None, red_col=None):
        if not rows:
            self.note("Nothing here."); return
        self.set_font("dv", "", 8); self.set_text_color(*INK); self.set_draw_color(*LINE)
        hs = FontFace(emphasis="BOLD", color=MUT, fill_color=SOFT, size_pt=7.5)
        with self.table(col_widths=widths, text_align=align or "LEFT", headings_style=hs, line_height=4.4,
                        borders_layout="HORIZONTAL_LINES", padding=1.4, first_row_as_headings=True,
                        cell_fill_color=(252, 252, 254), cell_fill_mode="ROWS") as t:
            r = t.row()
            for h in head: r.cell(h)
            for row in rows:
                r = t.row()
                for i, c in enumerate(row):
                    if red_col is not None and i == red_col and str(c).strip() not in ("", "0"):
                        r.cell(str(c), style=FontFace(emphasis="BOLD", color=RED))
                    else:
                        r.cell(_s(c))
        self.ln(2)

    def out(self):
        return bytes(self.output())


def _since(m, IST, tparse):
    t = tparse(m.get("since"))
    return t.astimezone(IST).strftime("%d %b") if t else ""


def daily(d, rows, getcat, PLAT, LABEL, clean, IST, tparse, cats):
    """Daily misses report: totals, by platform and category, then every check with its misses."""
    v1 = d.v1
    now = datetime.now(IST)
    import app
    N = app.nd_tasks            # one number everywhere: tasks, as on the dashboard and on Todoist
    app.set_persons(rows)
    for m in rows: m.setdefault("category", getcat(m))
    pdf = Doc("Daily misses report", f"{now.strftime('%A %d %b %Y, %H:%M IST')}. Every task that is not done; "
              "the same numbers as the dashboard's Not done page and the Todoist board. One task can have several misses. Read only.")
    back = N([m for m in d.rows if m.get("kind") == "cleanup"])
    clients = len({(m["platform"], m["place"]) for m in rows if m["check_no"] in (5, 10, 19)})
    pdf.kpis([(N(rows), f"Tasks not done ({len(rows)} misses)", RED if rows else GREEN), (clients, "Clients waiting", AMBER if clients else GREEN),
              (back, "Old backlog (not counted)", None), (sum(1 for h in d.health), "Feed faults", RED if d.health else GREEN)])
    if d.health:
        for h in d.health: pdf.note(f"SYSTEM FAULT, not a person's miss: {h['label']} feed silent, last data {h['ago']}.", RED)
    # category x platform grid
    pdf.h2("Not done by category and platform")
    grid = [[c] + [str(N([m for m in rows if m["category"] == c and m["platform"] == p])) for p in PLAT]
            + [str(N([m for m in rows if m["category"] == c]))] for c in cats]
    grid = [g for g in grid if g[-1] != "0"] or grid[:1]
    grid.append(["Total"] + [str(N([m for m in rows if m["platform"] == p])) for p in PLAT] + [str(N(rows))])
    pdf.tbl(["Category"] + list(PLAT.values()) + ["Total"], grid, (34,) + (13,) * len(PLAT) + (13,),
            align=("LEFT",) + ("RIGHT",) * (len(PLAT) + 1))
    # by person
    pdf.h2("Not done by whose miss")
    who = {}
    for m in rows: who.setdefault(m["person"], []).append(m)
    pdf.tbl(["Whose miss", "Tasks", "Misses"], [[k, str(N(v)), str(len(v))] for k, v in sorted(who.items(), key=lambda x: (-N(x[1]), x[0]))], (70, 20, 20), align=("LEFT", "RIGHT", "RIGHT"))
    pdf.note("A task that two people missed something on is listed under both, so this column adds up to more than the total.")
    # each check
    ALL = {**v1.CHECKS, **v1.BP_CHECKS}
    pdf.h2("Every check")
    pdf.tbl(["Check", "What it looks for", "Area", "Today"],
            [[LABEL(no), clean(w[1]), w[0], str(len(d.counted(no)) if no != 23 else "")] for no, w in ALL.items()],
            (16, 108, 40, 18), align=("LEFT", "LEFT", "LEFT", "RIGHT"), red_col=3)
    for no, w in ALL.items():
        items = d.counted(no)
        if not items or no == 23: continue
        pdf.h2(f"{LABEL(no)}  ·  {clean(w[1])}", f"{len(items)} miss" + ("" if len(items) == 1 else "es"))
        pdf.tbl(["Platform", "Group, project or client", "Item", "Whose miss", "Since"],
                [[PLAT.get(m["platform"], m["platform"]), _s(m["place"], 60), _s(clean(m["title"]), 120), _s(m["owner"], 40), _since(m, IST, tparse)]
                 for m in sorted(items, key=lambda m: (m["platform"], m["place"] or ""))],
                (18, 44, 76, 30, 14))
    pdf.note(f"Old backlog: {back} cards from before 1 Dec, listed once for cleanup and not counted. "
             "Full list on the dashboard: monitoring.insightfusionanalytics.com/v1?c=cleanup")
    return pdf.out()


def team(today, people, misses, only=None):
    """Team today: one summary table, then each person's overdue and due-today cards."""
    d = datetime.strptime(today, "%Y-%m-%d")
    order = sorted(people.items(), key=lambda kv: (-len(kv[1]["overdue"]), kv[0]))
    if only: order = [(w, p) for w, p in order if only.lower() in w.lower()]
    pdf = Doc("Team today" + (f": {order[0][0]}" if only and order else ""),
              f"{d.strftime('%A %d %b %Y')}. Each person's open Todoist cards by who they are assigned to: overdue first, then due today. "
              "Cards in a Completed column are left out.")
    import app
    tot = lambda k: sum(len(p[k]) for _, p in order)
    pdf.kpis([(len(order), "People", None), (tot("overdue"), "Overdue cards", RED if tot("overdue") else GREEN),
              (tot("today"), "Due today", AMBER if tot("today") else None), (misses.get(order[0][0], 0) if only and order else app.not_done_count(), "Tasks not done", None)])
    pdf.h2("Workload")
    pdf.tbl(["Person", "Overdue", "Due today", "Later or no date", "Not done"],
            [[w, str(len(p["overdue"])), str(len(p["today"])), str(len(p["later"]) + len(p["nodate"])), str(misses.get(w, 0))] for w, p in order],
            (70, 26, 26, 32, 28), align=("LEFT", "RIGHT", "RIGHT", "RIGHT", "RIGHT"), red_col=1)
    def late(due):
        try: n = (d.date() - datetime.strptime(due, "%Y-%m-%d").date()).days
        except Exception: return "no date"
        return f"{n} days late" if n > 1 else "1 day late" if n == 1 else "today"
    for w, p in order:
        pdf.h2(w, f"{len(p['overdue'])} overdue  ·  {len(p['today'])} due today")
        rows = [["Overdue", _s(t, 110), _s(pr or "No project", 50), late(due)] for t, pr, due, _ in p["overdue"]]
        rows += [["Due today", _s(t, 110), _s(pr or "No project", 50), "today"] for t, pr, due, _ in p["today"]]
        if rows:
            pdf.tbl(["", "Card", "Project", "Due"], rows, (20, 96, 42, 24))
        else:
            pdf.note("Nothing overdue or due today.")
    return pdf.out()


def checks(d, what, PLAT, LABEL, clean, IST, tparse):
    """The checks list: every open item (what='items') or one line per check (what='summary')."""
    v1 = d.v1
    ALL = {**v1.CHECKS, **v1.BP_CHECKS}
    now = datetime.now(IST)
    if what == "summary":
        pdf = Doc("Checks: one line per check", f"{now.strftime('%d %b %Y, %H:%M IST')}. What each check read today and how many it counted.")
        pdf.tbl(["Check", "What it looks for", "Whose miss", "Today", "What it read"],
                [[LABEL(no), clean(w[1]), _s(w[2], 40), str(len(d.counted(no))) if no != 23 else "", _s(d.checked.get(no, (None, ""))[1], 160)]
                 for no, w in ALL.items()], (14, 66, 30, 14, 58), align=("LEFT", "LEFT", "LEFT", "RIGHT", "LEFT"), red_col=3)
        return pdf.out()
    pdf = Doc("Checks: every open item", f"{now.strftime('%d %b %Y, %H:%M IST')}. Every item the checks found today, counted or not, "
              "grouped by check.", landscape=True)
    rows = sorted(d.rows, key=lambda m: (m["check_no"], m["place"] or "", m["since"] or ""))
    kinds = {"cleanup": "old backlog", "info": "for the report", "ai_preview": "AI preview", "wrong": "marked as a wrong flag"}
    cur = None
    for m in rows:
        if m["check_no"] != cur:
            if cur is not None: _flush(pdf, buf)
            cur = m["check_no"]; buf = []
            n = sum(1 for x in rows if x["check_no"] == cur)
            pdf.h2(f"{LABEL(cur)}  ·  {clean(ALL.get(cur, ('', ''))[1])}", f"{n} items")
        kind = m.get("kind") or "miss"
        counted = "yes" if kind == "miss" and not m.get("dup_of") else "no, same client" if m.get("dup_of") else "no, " + kinds.get(kind, kind)
        buf.append([PLAT.get(m["platform"], m["platform"]), _s(m["place"], 60), _s(clean(m["title"]), 140), _s(m["owner"], 40),
                    _since(m, IST, tparse), counted, _s(m.get("detail"), 120)])
    if cur is not None: _flush(pdf, buf)
    if not rows: pdf.note("No items today.")
    return pdf.out()


def _flush(pdf, buf):
    pdf.tbl(["Platform", "Group or project", "Item", "Whose miss", "Since", "Counted", "Detail"], buf, (20, 46, 78, 34, 14, 26, 51))
