# PostgreSQL backup examples

Configure the example environment files before enabling the corresponding
systemd user services.

| Example | Purpose |
| --- | --- |
| `wal-sync.env.example` | Copy archived WAL segments to a backup host |
| `basebackup.env.example` | Create and retain physical base backups |
| `dump.env.example` | Schedule logical dumps and restore checks |

Run the corresponding script manually with your configuration before enabling
a timer. Keep the backup host and its credentials under your own control.
