"""Allow ``python -m foreman``."""

from foreman.cli.main import main

raise SystemExit(main())
