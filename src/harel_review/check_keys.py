"""Check the credentials for a live Make run before installing dependencies."""

import argparse
from pathlib import Path

from .api import PRICES, api_key
from .providers import ALIASES, credential_name


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "models",
        nargs=2,
        type=lambda name: ALIASES.get(name, name),
        choices=sorted(PRICES),
        metavar="MODEL",
    )
    parser.add_argument("--env-file", type=Path, required=True)
    args = parser.parse_args()

    required = {credential_name(model): model for model in args.models}
    missing = []
    for name, model in required.items():
        try:
            api_key(args.env_file, model)
        except (OSError, UnicodeError):
            parser.exit(
                1,
                f"Cannot read {args.env_file}. Check the file or export {name}.\n"
                "To replay Harel's supplied case offline, run: make run\n",
            )
        except ValueError:
            missing.append(name)
    if missing:
        names = " and ".join(missing)
        parser.exit(
            1,
            f"Live review requires {names}. Set the missing credentials in {args.env_file} "
            "or your shell, then rerun make e2e.\n"
            "To replay Harel's supplied case offline, run: make run\n",
        )


if __name__ == "__main__":
    main()
