import sys

from . import applog

applog.setup()

from .app import main  # noqa: E402

sys.exit(main())
