"""The one user interface: the pygame kiosk and the status socket beside it.

There is deliberately no second UI in this package, and no UI abstraction with
several backends. The kiosk (`app.ui.kiosk`) is a separate process that reads the
robot over the Unix status socket `app.ui.status` serves, and it can only ever
ask for a halt: it never opens the serial link and never requests motion
(AGENTS.md rule 1). A web dashboard, a headless terminal UI and a boot-screen UI
used to live here as well; none of them was ever launched by any unit, script or
caller, and the dashboard's command endpoints answered `executed: false` because
they had no path to the robot. They were removed on 2026-11-01 so that exactly
one UI can be started, and so that no boot has to decide between two.

If a second surface is ever genuinely needed it must be built on this socket,
not beside it.
"""
