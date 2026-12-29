"""Velopack-compatible desktop entry point; SDK startup precedes app imports."""
import velopack

if __name__ == '__main__':
    velopack.App().set_auto_apply_on_startup(False).run()
    from backend.desktop_host import main
    raise SystemExit(main())
