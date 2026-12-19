.. _cloud-setup:

Setting Up a Cloud Backup Destination
=========================================================

|PROJNAME| backs up to Amazon S3 (AWS), Azure Blob Storage and Google Cloud
Storage. A cloud backup destination needs a private bucket (Azure: a
container) and a credential that lets |PROJNAME| use it. |PROJNAME| saves the
credential in your operating system's keyring, under a name you choose for the
destination (its storage definition name).

Fast path
---------

If you want a fast path to getting up and running, let |PROJNAME| set it all
up for you:

.. code-block::

   oakchet-backup cloud create my-cloud-backup

You sign in to your cloud provider, choose or name the bucket, review what
setup will do, and confirm. |PROJNAME| creates the bucket and a credential
limited to it, then saves the destination. Your sign-in is removed when setup
ends; backups use only the limited credential.

The trade-off: for a few minutes, |PROJNAME| has broad access to your cloud
account. If you want more control, with security benefits the fast path does
not have, read on and see the other ways below.

Choosing a way
--------------

``oakchet-backup cloud setup <name>`` asks which way you want, then continues with it.
Each way also has its own command:

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Way
     - What happens
   * - 1. |PROJNAME| sets it up |br|
       ``oakchet-backup cloud create``
     - You sign in; |PROJNAME| creates the bucket and a limited credential.
       Easiest. |PROJNAME| has broad access to your account for a few minutes.
   * - 2. A script you run |br|
       ``oakchet-backup cloud script``
     - |PROJNAME| writes a short script. You read it, then run it in your
       cloud provider's browser terminal, signed in there as yourself. It
       creates the bucket and a limited credential, and saves the credential
       to a file you download. |PROJNAME| never has access to your account.
   * - 3. A credential you already have |br|
       ``oakchet-backup cloud add``
     - You made the bucket and credential yourself, for example by hand in
       the provider's portal (see :ref:`cloud-setup-by-hand`), or with way 2.
       |PROJNAME| never signs in to your account.

Whichever way you choose, the credential can read, create and list backup
files, but cannot delete them, or overwrite them (AWS: versioning keeps an
overwritten file's old version). Press Ctrl+C at any prompt to stop.

Way 1: |PROJNAME| sets it up
--------------------------------

.. code-block::

   oakchet-backup cloud create my-aws-backup --provider aws
   oakchet-backup cloud create my-azure-backup --provider azure --credential-years 2
   oakchet-backup cloud create my-gcs-backup --provider gcs --oauth-client-file <path>

* Nothing is created before you confirm, and nothing is ever deleted or
  overwritten. If you stop while it is creating, what was already created is
  kept, and listed.
* Azure: the credential is a SAS made from an access policy on the container.
  ``--credential-years`` sets how long it is valid (default: 5). Deleting the
  policy revokes it.
* Google Cloud: signing in needs a Google OAuth client file (a "Desktop app"
  client), given with ``--oauth-client-file`` or the
  ``ATBU_GCS_OAUTH_CLIENT_FILE`` environment variable.

Way 2: a script you run in your cloud's browser terminal
--------------------------------------------------------

.. code-block::

   oakchet-backup cloud script my-aws-backup --provider aws

|PROJNAME| writes the script to the current folder (or ``--out <folder>``).
Then:

#. Read the script. The settings at its top (e.g., bucket name, region) can
   be changed.
#. Open your provider's browser terminal, signed in as yourself: AWS
   CloudShell, Azure Cloud Shell or Google Cloud Shell. |PROJNAME| prints how
   to get there.
#. Upload the script there, and run it with ``bash <script name>``.
#. Download the credential file it made, and add the destination with it:

   .. code-block::

      oakchet-backup cloud add my-aws-backup --file <the downloaded file>

The script never deletes anything, and never changes what already exists,
except that for Google Cloud, it gives the new service account its roles on
an existing bucket.

``oakchet-backup cloud setup <name>``, way 2, does all of this in one go: it writes the
script, then asks for the downloaded file.

Way 3: a credential you already have
------------------------------------

.. code-block::

   oakchet-backup cloud add my-cloud-backup
   oakchet-backup cloud add my-aws-backup --file <path to the access key .csv>
   oakchet-backup cloud add my-gcs-backup --file <path to the key .json>

The credential can be:

* an |PROJNAME| credential file (made by way 2; any provider);
* AWS: an access key ID and secret (asked, hidden), or the .csv AWS offers
  when the key is created;
* Azure: the container's "Blob SAS URL" (preferred: it names the storage
  account and container) or its "Blob SAS token", from the container's
  "Shared access tokens" page in the portal. A storage account key also
  works, but gives full access to the storage account: |PROJNAME| warns;
* Google Cloud: a service account key .json file.

|PROJNAME| asks for anything the credential does not say, such as the bucket's
name. Before anything is saved, it checks the credential can list the bucket.
If the credential was read from a file, it then offers to delete the file.

Replacing a credential
----------------------

To replace a destination's credential, for example after rotating an AWS
access key, or when an Azure SAS expires:

.. code-block::

   oakchet-backup cloud set-credential my-aws-backup
   oakchet-backup cloud set-credential my-aws-backup --file <path to the new access key .csv>

The new credential is read as ``oakchet-backup cloud add`` reads one, and must be for
the same bucket (or container): a credential for another is refused. It is
checked before anything is saved; if the check fails, nothing is changed. Only
the credential changes; the backup encryption key and everything else stay.

The old credential still works until you revoke it in your cloud provider's
site: |PROJNAME| says where.

.. _cloud-setup-by-hand:

Setting it up by hand in the portal
-----------------------------------

These are general steps, not click-by-click: portals change over time. They
make what ``oakchet-backup cloud create`` makes. ``oakchet-backup cloud guide <provider>`` shows
the same steps.

AWS
^^^

In the AWS console (https://console.aws.amazon.com):

#. S3: create a bucket in the region you want. Keep "Block all public access"
   on, and turn on Bucket Versioning (an overwritten file's old version is
   kept). (Search the console for "S3".)
#. IAM: create a user for backups. It needs no console access. (Search the
   console for "IAM", then choose Users.)
#. On the user's Permissions tab: Add permissions > Create inline policy >
   JSON. Paste this policy: it allows listing, uploading and reading in this
   bucket only (no delete, no old versions). Replace ``<bucket>`` (twice) with
   your bucket's name, or run ``oakchet-backup cloud guide aws --bucket <bucket>`` to
   have it filled in. Name it ``oakchet-<bucket>``.

   .. code-block:: json

      {
        "Version": "2012-10-17",
        "Statement": [
          {
            "Sid": "ListTheBucket",
            "Effect": "Allow",
            "Action": ["s3:ListBucket"],
            "Resource": "arn:aws:s3:::<bucket>"
          },
          {
            "Sid": "UploadAndReadObjects",
            "Effect": "Allow",
            "Action": ["s3:PutObject", "s3:GetObject", "s3:AbortMultipartUpload"],
            "Resource": "arn:aws:s3:::<bucket>/*"
          }
        ]
      }

#. On the user's Security credentials tab: Create access key (use case:
   "Application running outside AWS"), then "Download .csv file". The secret
   is shown only on that page.
#. ``oakchet-backup cloud add <name> --file <the .csv file>``. |PROJNAME| asks for the
   bucket's name and finds its region.

Azure
^^^^^

In the Azure portal (https://portal.azure.com):

#. Storage accounts: create a storage account (Standard performance;
   redundancy as you like, e.g., LRS). Keep anonymous (public) access to blobs
   off. (Search the portal for "Storage accounts".)
#. In the storage account, Containers: add a container (private, the
   default).
#. In the container, Access policy: add a stored access policy with Read,
   Create and List only (no overwrite, no delete), and an expiry date, e.g.,
   in 5 years. Deleting the policy later revokes the SAS without affecting
   anything else.
#. In the container, Shared access tokens: choose the access policy, signing
   key "Key 1", then "Generate SAS token and URL". Copy the "Blob SAS URL".
#. ``oakchet-backup cloud add <name> --provider azure``, and paste the Blob SAS URL
   (hidden input). It names the storage account and container, so |PROJNAME|
   asks nothing else.

Google Cloud
^^^^^^^^^^^^

In the Google Cloud console (https://console.cloud.google.com), in the
project you want:

#. Cloud Storage: create a bucket in the location you want. Keep public
   access prevention on and access control "Uniform". (Search the console for
   "Buckets".)
#. IAM & Admin > Service Accounts: create a service account for backups. Give
   it no roles on the project. (Search the console for "Service accounts".)
#. In the bucket, Permissions tab: Grant access. Principal: the service
   account's email. Roles: "Storage Object Creator" and "Storage Object
   Viewer" (upload new, read and list only; no overwrite, no delete).
#. In the service account, Keys tab: Add key > Create new key > JSON. Google
   downloads the key file. If key creation is refused, an organization policy
   blocks it (iam.disableServiceAccountKeyCreation).
#. ``oakchet-backup cloud add <name> --file <the .json key file>``. |PROJNAME| asks for
   the bucket's name.

After setup
-----------

Use the destination by its name. |PROJNAME| shows these examples when setup
succeeds:

.. code-block::

   # Back up (all files the first time; after that, changed files only, with deduplication):
   oakchet-backup backup C:\MyData storage-def:my-cloud-backup --ih

   # Restore the last backup:
   oakchet-backup restore storage-def:my-cloud-backup C:\MyData-restored

   # Verify every file of the last backup:
   oakchet-backup verify storage-def:my-cloud-backup backup:last files:*

See :ref:`cloud-and-local-backup` for more on backing up and restoring.

.. |br| raw:: html

   <br />
