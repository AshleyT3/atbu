# Copyright 2022-2024 Ashley R. Thomas
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import setuptools

atbu_constants = {}
with open("./src/oakchet_backup/backup/constants.py", encoding="utf-8") as fp:
    # pylint: disable-next=exec-used
    exec(fp.read(), atbu_constants)

# Redirect from long_description to github README.rst since
# PyPi chokes on this particular README.rst.
# with open("README.rst", "r", encoding="utf-8") as fh:
#    long_description = fh.read()

setuptools.setup(
    name="oakchet-backup",
    version=atbu_constants['ATBU_VERSION_STRING'],
    author="Ashley R. Thomas",
    author_email="ashley.r.thomas.701@gmail.com",
    description= (
        "OakChet Backup supports local/cloud backup/restore "
        "as well as local file integrity diff tool for helping in "
        "efforts to manage file integrity, duplication, and bitrot detection."
    ),
    entry_points = {
        'console_scripts': [
            'oakchet-backup=oakchet_backup.backup.command_line:main',
            'ocbackup=oakchet_backup.backup.command_line:main',
            'oakbak=oakchet_backup.backup.command_line:main',
        ]
    },
    long_description="""
OakChet Backup is a local/cloud backup/restore command-line utility with
optional deduplication and bitrot detection, plus a little utility with
useful digest-based directory file diff'ing. Formerly ATBU (atbu-pkg).

Install: `pip install oakchet-backup`

Commands: `oakchet-backup`, or the shorter `ocbackup` or `oakbak`.

GitHub: https://github.com/AshleyT3/oakchet-backup

Documentation: https://oakchet-backup.readthedocs.io/en/latest/
""",
    long_description_content_type="text/markdown",
    url="https://github.com/AshleyT3/oakchet-backup",
    project_urls={
        "Bug Tracker": "https://github.com/AshleyT3/oakchet-backup/issues",
    },
    classifiers=[
        "Programming Language :: Python :: 3",
        "Programming Language :: Python :: 3.12",
        "Programming Language :: Python :: 3.13",
        "Programming Language :: Python :: 3.14",
        "Programming Language :: Python :: 3.15",
        "Operating System :: OS Independent",
        "Topic :: System :: Archiving :: Backup",
    ],
    license="Apache-2.0",
    license_files=["LICENSE"],
    package_dir={"": "src"},
    packages=setuptools.find_namespace_packages(where="src"),
    python_requires=">=3.12",
    install_requires=[
        "atbu-common-pkg >= 0.0.13",
        "atbu-mp-pipeline-pkg >= 0.0.13",
        "cryptography >= 44.0.0",
        "pwinput >= 1.0.3",
        "keyring >= 25.5.0",
        "apache-libcloud >= 3.8.0",
        "boto3 >= 1.44.0",
        "azure-storage-blob >= 12.24.0",
        "azure-identity >= 1.27.1",
        "azure-identity-broker >= 1.3.0; sys_platform == 'win32'",
        "azure-mgmt-resource >= 26.0.0",
        "azure-mgmt-resource-subscriptions >= 1.0.0",
        "azure-mgmt-storage >= 25.3.0",
        "google-auth >= 2.37.0",
        "google-auth-oauthlib >= 1.5.0",
        "google-cloud-storage >= 2.19.0",
        "google-resumable-media >= 2.7.2",
        "tabulate >= 0.9.0",
        "Send2Trash >= 1.8.3",
    ]
)
