"""Category rules on IFA-style names (fictional people). Run: python3 tests/test_categories.py"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("COLLECTOR_DB", "/tmp/cat-test.db")
import categorize as C
team = ["anmol pathak", "chirag pandya", "ajinkya dhumal", "temi", "mohanapriyabal", "sambhavi", "ifa (this phone)"]
clients = {"Zorvan": {"zorvan"}, "Lee": {"lee"}, "Michael": {"michael", "brightwater"}, "Varun Kalra": {"varun", "kalra"},
           "Dario Torres Pathak": {"dario", "torres", "pathak"}, "Kestrel": {"kestrel"}}
fails = []
def check(name, platform, n, want_cat, want_proj=None, info=None, kind=None):
    cat, proj, why = C.categorize(platform, n, info or {"is_group": True}, kind, clients, team)
    ok = cat == want_cat and (want_proj is None or proj == want_proj)
    print(("PASS " if ok else "FAIL ") + f"{name}: {cat} / {proj} ({why})"); ok or fails.append(name)
check("client WhatsApp group", "whatsapp", "IFA - Client - EA optimisation - Zorvan - Stock", "Project Management", "Zorvan")
check("same client in Upwork", "upwork", "Zorvan Quill, Zorvan Q", "Project Management", "Zorvan", {}, "clients")
check("same client in Todoist", "todoist", "Zorvan Pilot", "Project Management", "Zorvan")
check("Upwork lead with no project = Sales", "upwork", "Sam Example", "Sales", None, {}, "clients")
check("first name alone does not link a full-name client", "upwork", "Michael Smith", "Sales", None, {}, "clients")
check("surname elsewhere does not link", "upwork", "Morgan Lee, Example Farms", "Sales", None, {}, "clients")
check("team direct chat = Internal Team Member", "whatsapp", "Anmol Pathak", "Internal Team Member", "Anmol Pathak", {"is_group": False}, "direct")
check("unknown direct chat = Unsorted", "whatsapp", "+91 93983 27577", "Unsorted", None, {"is_group": False}, "direct")
check("hiring group named by role", "whatsapp", "IFA - Applicants - Video Editor", "Hiring", "Video Editor")
check("shortlisted group same role", "whatsapp", "IFA - Shortlisted - Video Editor", "Hiring", "Video Editor")
check("Upwork applicant named by job", "upwork", "Alex Applicant", "Hiring", "Operations Head and Project Manager", {"topic": "Operations Head and Project Manager (expert): two-week paid trial"}, "hiring")
check("hackathon", "todoist", "2026-11 Workflow Automation Hackathon", "Hackathon")
check("client audits group is not a client named Claude", "telegram", "IFA - Int - Client Project Audits - Algo Trading - Claude", "Project Management", "Client project audits")
check("sales pipeline", "telegram", "IFA - Int - Upwork Client Pipeline - Ops", "Sales")
check("mistakes spotted = management", "whatsapp", "IFA - Int - Mistakes spotted", "Management Tasks")
check("account access is not finance", "whatsapp", "IFA - Int - account access", "Management Tasks")
check("accounts = finance", "whatsapp", "IFA - Accounts", "Finance & Legal")
check("product dev", "telegram", "IFA - Int - Product Dev - Claude", "Product Development")
check("template left in Rest", "todoist", "Sales Blueprint", "Rest", "Templates and tests")
print(f"\n{len(fails)} failed" if fails else "\nall passed"); sys.exit(1 if fails else 0)
