.. |PROJNAMELONG| replace:: OakChet Backup & Persistent File Information
.. |PROJNAME| replace:: OakChet Backup
.. |PKGNAME| replace:: oakchet-backup

|PROJNAME| Getting Started
=========================================================

Setup
-----

|PROJNAME| has been tested on Python 3.9.12 and higher... so first install Python, possibly creating a virtual environment if you wish.

After your environment is setup with Python...

To use |PROJNAME|, first install it using pip |PKGNAME|:

.. code-block::

   pip install |PKGNAME|

Renamed from ATBU
^^^^^^^^^^^^^^^^^
|PROJNAME| was named ATBU until version 0.1.0. What changed and what did not:

* Install with ``pip install oakchet-backup``. The commands are ``oakchet-backup``, ``ocbackup`` and ``oakbak`` (all the same). The last ``atbu-pkg`` release installs |PROJNAME| and keeps an ``atbu`` command that does the same.
* Existing backups, configurations and keys keep working as they are, and nothing is moved. A home folder or backup destination that already has a ``.atbu`` folder keeps using it; a new one gets ``.oakchet/backup`` (``config.json``, ``stgdef--<name>.json``, ``history``). OS keyring entries made before the rename are still found.
* Backups made before August 2024 (atbu-pkg 0.0.38 or earlier) kept their backup history as JSON, which |PROJNAME| no longer reads. Convert it once by running one backup with atbu-pkg 0.0.39 (in a separate Python venv) using ``--db-type sqlite``, for example ``atbu backup <source> <destination> --ip --db-type sqlite``.
* The walkthroughs below were recorded before the rename, so they show ``atbu`` commands and ``.atbu`` folders. Use ``oakchet-backup`` (or ``oakbak``) where they show ``atbu``.

Walkthroughs
^^^^^^^^^^^^

.. toctree::
   :maxdepth: 1

   backup-restore-walkthrough
   persistent-file-info-walkthrough
