import os

# Tests make commits and merges in scratch repositories. Give git an identity, so they
# pass on machines that have none configured, such as CI runners.
for variable, value in {
    "GIT_AUTHOR_NAME": "Kanbot Tests",
    "GIT_AUTHOR_EMAIL": "tests@example.com",
    "GIT_COMMITTER_NAME": "Kanbot Tests",
    "GIT_COMMITTER_EMAIL": "tests@example.com",
}.items():
    os.environ.setdefault(variable, value)
