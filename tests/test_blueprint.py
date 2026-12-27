import blueprint as B, v1, todoist_push as T


def test_every_running_check_has_one_clear_id():
    for no in v1.CHECKS:
        assert B.CHECK.get(no), f"check {no} has no rule"
    ids = [i for v in B.CHECK.values() for i in v]
    assert set(ids) == set(B.CARD) and len(set(B.CARD.values())) == len(B.CARD) == 43


def test_the_id_follows_the_category():
    assert B.rule_id(24, "Project Management") == "PM-TD-02" and B.rule_id(24, "Sales") == "SA-TD-02"
    assert B.rule_id(24, "Management Tasks") == "PM-TD-02"          # written only under PM and Sales
    assert B.rule_id(1401) == "BP 401"


def test_the_id_is_read_and_replaced_cleanly():
    assert B.PRE.sub("", "PM-TD-02 · A card moved") == "A card moved" and B.PRE.sub("", "A card moved") == "A card moved"


def mk(n=3):
    want = {f"k{i}": {"board": "main", "col": "PM · CRM", "content": f"Card {i}", "labels": ["Rhea"], "description": "x", "priority": 1, "sort": (i,)} for i in range(n)}
    st = {"projects": {"p": {"id": "p", "name": f"Not done ({n})"}}, "sections": [{"id": "s", "project_id": "p", "name": "PM · CRM", "section_order": 1}],
          "items": [{"id": f"t{i}", "project_id": "p", "section_id": "s", "content": f"Card {i}", "labels": ["Rhea"], "description": "x", "priority": 1, "child_order": i} for i in range(n)]}
    return want, st, lambda: T.differ(want, {"main": ["PM · CRM"]}, {"main": n}, {"main": "p"}, {f"k{i}": f"t{i}" for i in range(n)}, st)


def test_the_comparison_finds_every_kind_of_difference():
    assert mk()[2]() == []
    for change, word in ((lambda st: st["items"].pop(), "missing"), (lambda st: st["items"].append({**st["items"][0], "id": "new"}), "extra"),
                         (lambda st: st["items"][1].update(content="Other"), "title"), (lambda st: st["items"][1].update(labels=[]), "person"),
                         (lambda st: st["items"][1].update(description="y"), "text"), (lambda st: st["items"][0].update(child_order=9), "order"),
                         (lambda st: st["items"][0].update(section_id="z"), "column"), (lambda st: st["projects"]["p"].update(name="Not done (2)"), "board name")):
        want, st, go = mk(); change(st)
        assert any(word in f for f in go()), word
