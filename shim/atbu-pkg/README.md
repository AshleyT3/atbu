# atbu-pkg is now OakChet Backup

ATBU was renamed to OakChet Backup. New releases are published as
[oakchet-backup](https://pypi.org/project/oakchet-backup/). Or, go to
https://pypi.org and search for oakchet-backup.

Install: `pip install oakchet-backup`

This atbu-pkg release (0.1.0) is the last one. It contains no code: it
installs oakchet-backup and keeps an `atbu` command that does the same as
`oakchet-backup`. Upgrading an earlier atbu-pkg (`pip install -U atbu-pkg`)
replaces it with oakchet-backup. Earlier atbu-pkg releases stay available.

What changed and what did not:

* The commands are `oakchet-backup`, `ocbackup` and `oakbak` (all the
  same). `atbu` comes only with this package.
* Existing backups, configurations and keys keep working as they are, and
  nothing is moved. A home folder or backup destination that already has a
  `.atbu` folder keeps using it; a new one gets `.oakchet/backup`. OS
  keyring entries made before the rename are still found.
* Backups made before August 2024 (atbu-pkg 0.0.38 or earlier) kept their
  backup history as JSON, which OakChet Backup no longer reads. Convert it
  once by running one backup with atbu-pkg 0.0.39 (in a separate Python
  venv) using `--db-type sqlite`, for example
  `atbu backup <source> <destination> --ip --db-type sqlite`.

GitHub: https://github.com/AshleyT3/oakchet-backup

Documentation: https://oakchet-backup.readthedocs.io/en/latest/
