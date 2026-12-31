# PostgreSQL replica example

Configure an existing PostgreSQL 18 standby and set its data directory and
Apptainer image in `replica.env.example`. Install the configured file as
`~/.scitex/pg/replica.env` and the preflight script under `~/.scitex/pg/bin/`
before enabling the systemd user service. The preflight script checks the
existing directory and restores required empty directories.
