# Install self-contained releases from pinned skills

The installer reads organization skills from a pinned revision so switching
branches cannot change which files it uses. It installs the plugin, CLI
and runtime outside the checkout so a clean build leaves the active release
intact.

Each Automated run retains its original runtime and Worker skill set in
the private Actions repository so recovery uses the same release after
an upgrade.
