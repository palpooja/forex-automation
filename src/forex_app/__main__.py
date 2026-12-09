import sys
from pathlib import Path

if __name__ == "__main__":
    args = sys.argv[1:]
    console = Path(sys.executable).stem == "ForexCLI"
    if not console and (not args or args[0] == "gui"):
        from forex_app.gui import main
        raise SystemExit(main(args[1:]))
    if not args or args[0] in ("run", "wizard"):
        from forex_app.wizard import main
        raise SystemExit(main(args[1:]))
    from forex_app.cli import main
    raise SystemExit(main())
