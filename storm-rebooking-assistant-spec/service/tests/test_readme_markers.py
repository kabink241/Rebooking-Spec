from pathlib import Path

from scripts.record_demo import END, START, replace_block

README = Path(__file__).resolve().parents[2] / "README.md"


def test_the_repo_readme_has_exactly_one_marker_pair_so_record_demo_can_write_it():
    text = README.read_text(encoding="utf-8")
    assert text.count(START) == 1 and text.count(END) == 1 and text.index(START) < text.index(END)
    assert "BKG-10023" in replace_block(text, "BKG-10023 block").split(START)[1]
