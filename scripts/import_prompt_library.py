"""One-time local import of character data and a LoRA trigger notebook."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.prompt_library import PromptLibrary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--characters', type=Path)
    parser.add_argument('--loras', type=Path)
    parser.add_argument('--replace-characters', action='store_true')
    parser.add_argument('--overwrite-loras', action='store_true',
                        help='Replace notebook imports, including any manual edits.')
    parser.add_argument('--bind', action='append', default=[], metavar='NAME=FILENAME',
                        help='Explicitly bind an imported notebook name to its complete LoRA filename.')
    args = parser.parse_args()
    bindings = {}
    for raw in args.bind:
        name, separator, filename = raw.partition('=')
        if not separator or not name.strip() or not filename.strip():
            parser.error('--bind requires NAME=FILENAME')
        bindings[name.strip()] = filename.strip()
    library = PromptLibrary(args.root)
    report = {}
    try:
        if args.characters:
            report['characters'] = library.import_characters(args.characters, replace=args.replace_characters)
        if args.loras:
            report['loras'] = [{'name': item['name'], 'filename': item['filename'],
                                'segments': len(item['segments'])} for item in
                               library.import_lora_text(args.loras, overwrite=args.overwrite_loras, bindings=bindings)]
        print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        library.close()


if __name__ == '__main__':
    main()
