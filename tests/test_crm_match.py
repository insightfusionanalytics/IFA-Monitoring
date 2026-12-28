import os, tempfile, types
os.environ.setdefault("COLLECTOR_DB", os.path.join(tempfile.mkdtemp(), "t.db"))
import v1

def card(id, content, desc="", stage="lead"):
    import re
    lines = [x.strip() for x in re.findall(r"^\W*whatsapp\W*:\s*(.+)$", desc, re.I | re.M)]
    return {"id": id, "content": content, "description": desc, "stage": stage, "section": stage, "key": v1.client_name(content), "wa_lines": lines, "wa_line": " / ".join(lines),
            "rooms": set(re.findall(r"room_[0-9a-f]+", desc)), "phones": {v1.digits(x)[-10:] for x in re.findall(r"\+\d[\d ]{9,}", desc)}}

def ctx(*cards):
    c = types.SimpleNamespace(cards=list(cards), wa_names={}); v1.index_cards(c); return c

def test_every_whatsapp_line_on_a_card_counts():
    c = ctx(card("1", "Nadia Berg", "WhatsApp: IFA - Client - Model - Nadi\nWhatsApp: IFA - Client - Nadi - Stock"))
    assert v1.card_for(c, "IFA - Client - Nadi - Stock")["id"] == v1.card_for(c, "IFA - Client - Model - Nadi")["id"] == "1"

def test_a_shared_first_name_is_not_a_match():
    c = ctx(card("1", "Rolf Adler"), card("2", "Rolf Brandt"), card("3", "Tina Kohl"))
    assert v1.card_for(c, "IFA - Backtesting - Rolf - Stock") is None and "2 CRM cards could be" in v1.no_card_why(c, "IFA - Backtesting - Rolf - Stock")
    assert v1.card_for(c, "Rolf Brandt, Brandt GmbH")["id"] == "2"       # the second card with that first name is found too
    assert v1.card_for(c, "IFA - Backtesting - Tina Lorenz") is None and v1.card_for(c, "Tina K.")["id"] == "3" and v1.card_for(c, "Tina S.") is None

def test_upwork_room_and_number_on_the_card():
    c = ctx(card("1", "Otto (via Hans)", "Room: https://www.upwork.com/ab/messages/rooms/room_12ab34cd\nWhatsApp personal: +49 151 2345 6789"))
    assert v1.card_for(c, "Hans M.", room="room_12ab34cd")["id"] == "1" and v1.card_for(c, "+49 151 23456789")["id"] == "1"
    from common import mask
    assert "room_12ab34cd12ab34cd12ab34cd" in mask("Room: https://x/rooms/room_12ab34cd12ab34cd12ab34cd") and "[hidden]" in mask("abc123def456ghi789jkl012mno345")

def test_test_cards_are_not_clients():
    assert all(v1.TEST_CARD.match(x) for x in ("test", "test 3", "TEST client — delete me")) and not v1.TEST_CARD.match("Testa Rossi")
