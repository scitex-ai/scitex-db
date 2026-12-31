# PostgreSQL deployment examples

The Compose example runs a PostgreSQL 18 primary with WAL archiving. Copy
`postgres.env.example` to `.env`, configure the paths and listen addresses for
your host, then run `docker compose config` to check the settings.

- [Backups and restore checks](backup/README.md)
- [Replica service](replica/README.md)
