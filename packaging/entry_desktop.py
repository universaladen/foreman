"""The standalone ``foreman-desktop.exe``."""

import sys

from foreman.desktop.app import main
from foreman.tools import frozen

frozen.restore_dll_search()
sys.exit(main())
