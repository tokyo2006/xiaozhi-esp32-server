#!/usr/bin/env python3
"""Patch the *image's own* connection.py to inject data/persona.md into the
system prompt. Run on a pristine file copied out of the image so the result is
always version-matched with the runtime it ships next to."""
import sys
from pathlib import Path

MARK = "[用户偏好，长期有效]"
PLACEHOLDER = "@@PERSONA_MARK@@"

OLD = '''        self.prompt_manager.update_context_info(self, self.client_ip)
        enhanced_prompt = self.prompt_manager.build_enhanced_prompt(
            self.config["prompt"],
'''

NEW = '''        self.prompt_manager.update_context_info(self, self.client_ip)
        user_prompt = self.config["prompt"]
        try:
            _persona_file = Path("data/persona.md")
            if _persona_file.is_file():
                _persona_text = _persona_file.read_text(encoding="utf-8").strip()
                if _persona_text:
                    user_prompt = (
                        user_prompt
                        + "\\n\\n@@PERSONA_MARK@@\\n"
                        + _persona_text
                    )
        except OSError:
            pass
        enhanced_prompt = self.prompt_manager.build_enhanced_prompt(
            user_prompt,
'''.replace(PLACEHOLDER, MARK)

IMPORT_LINE = "from pathlib import Path\n"


def main() -> int:
    target = Path(sys.argv[1])
    text = target.read_text(encoding="utf-8")

    if MARK in text:
        print("already patched, skipping")
        return 0

    if OLD not in text:
        print("ERROR: anchor block not found in", target, file=sys.stderr)
        return 1

    text = text.replace(OLD, NEW, 1)

    # Path must be available at module scope for the injected block
    head = text.split("class ", 1)[0]
    if "from pathlib import Path" not in head and "import pathlib" not in head:
        text = IMPORT_LINE + text

    target.write_text(text, encoding="utf-8")
    print("patched", target)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
