"""python3 manage.py invite <username> [admin|viewer]   prints a one-time link (48 hours) to set the password"""
import sys
from app import new_invite
if len(sys.argv) >= 3 and sys.argv[1] == "invite":
    print(new_invite(sys.argv[2].lower(), sys.argv[3] if len(sys.argv) > 3 else "admin"))
else:
    print(__doc__)
