import os
import subprocess
import json
import time
from typing import Any
import re
from collections import defaultdict

# GHCR owner and image base name. Set from --owner/--image-name in main() (which
# default to the GITHUB_REPOSITORY_OWNER / GITHUB_REPOSITORY env vars Actions sets)
# before any get_images()/get_manifests() call.
OWNER = "bleggett"
IMAGE_NAME = "drelbsos"
# Each build profile publishes to its own OCI repo, <image_name>-<profile>. Set
# from --profiles in main() before any get_images()/get_manifests() call.
PROFILES = ["nvidia", "server"]

# Package manifest written by the Run Rechunker step of build.yml: a JSON
# object of package name -> "version-release".
PACKAGES_LABEL = "dev.drelbsos.packages"

RETRIES = 3
RETRY_WAIT = 5
FEDORA_PATTERN = re.compile(r"\.fc\d\d")
STABLE_START_PATTERN = re.compile(r"^\d+\.\d+")

PATTERN_ADD = "\n| ✨ | {name} | | {version} |"
PATTERN_CHANGE = "\n| 🔄 | {name} | {prev} | {new} |"
PATTERN_REMOVE = "\n| ❌ | {name} | {version} | |"
PATTERN_PKGREL_CHANGED = "{prev} ➡️ {new}"
PATTERN_PKGREL = "{version}"
COMMON_PAT = "### All Images\n| | Name | Previous | New |\n| --- | --- | --- | --- |{changes}\n\n"
OTHER_PAT = "### {name} Images\n| | Name | Previous | New |\n| --- | --- | --- | --- |{changes}\n\n"

COMMITS_FORMAT = "### Commits\n| Hash | Subject |\n| --- | --- |{commits}\n\n"
COMMIT_FORMAT = "\n| **[{short}](https://github.com/{owner}/{image}/commit/{hash})** | {subject} |"

CHANGELOG_TITLE = "{tag}: {pretty}"
CHANGELOG_FORMAT = """\
{handwritten}

From previous `{target}` version {prev} there have been the following changes. **One package per new version shown.**

### Major packages
| Name | Version |
| --- | --- |
| **Kernel** | {pkgrel:kernel} |
| **Sway** | {pkgrel:sway} |
| **NVIDIA drivers** | {pkgrel:nvidia-driver} |

{changes}

### How to update
For current DrelbsOS users, type the following to switch to this version:
```bash
sudo bootc upgrade
```
### How to switch
For bootc users, type the following to switch to this version:
```bash
{switch}
```
"""
HANDWRITTEN_PLACEHOLDER = """\
This is an automatically generated changelog for release `{curr}`."""

BLACKLIST_VERSIONS = [
    "kernel",
    "mesa-filesystem",
    "gamescope",
    "gnome-control-center-filesystem",
    "plasma-desktop",
    "atheros-firmware",
]


def get_images():
    for profile in PROFILES:
        yield f"{IMAGE_NAME}-{profile}", profile


def get_manifests(targets: dict[str, str]):
    """Fetch manifests for a mapping of image name -> tag."""
    out = {}
    for j, (img, target) in enumerate(targets.items()):
        output = None
        print(f"Getting {img}:{target} manifest ({j+1}/{len(targets)}).")
        for i in range(RETRIES):
            try:
                output = subprocess.run(
                    ["skopeo", "inspect", f"docker://ghcr.io/{OWNER}/{img}:{target}"],
                    check=True,
                    stdout=subprocess.PIPE,
                ).stdout
                break
            except subprocess.CalledProcessError:
                print(
                    f"Failed to get {img}:{target}, retrying in {RETRY_WAIT} seconds ({i+1}/{RETRIES})"
                )
                time.sleep(RETRY_WAIT)
        if output is None:
            print(f"Failed to get {img}:{target}, skipping")
            continue
        out[img] = json.loads(output)
    return out


def get_tags(manifest: dict[str, Any]):
    """Get the current and previous tags to compare.

    Finds all stable version tags and returns the two most recent ones.
    """
    tags = []

    for tag in manifest["RepoTags"]:
        # Skip old YYYYMMDD format tags (e.g., 43.20260117)
        if re.match(r'^\d+\.\d{8}$', tag):
            continue
        if re.match(STABLE_START_PATTERN, tag):
            tags.append(tag)

    tags = sorted(tags)

    if len(tags) < 1:
        raise ValueError(f"Need at least 1 stable tag to generate changelog, found {len(tags)}")

    # A freshly-created per-profile repo only has the current tag and no
    # predecessor to diff against; release it against itself (empty diff).
    if len(tags) < 2:
        return tags[-1], tags[-1]

    # Return the two most recent tags
    return tags[-2], tags[-1]


def get_packages(manifests: dict[str, Any]):
    packages = {}
    for img, manifest in manifests.items():
        try:
            packages[img] = json.loads(manifest["Labels"][PACKAGES_LABEL])
        except Exception as e:
            print(f"Failed to get packages for {img}:\n{e}")
    return packages


def get_versions(manifests: dict[str, Any]):
    return {
        img: {pkg: re.sub(FEDORA_PATTERN, "", v) for pkg, v in pkgs.items()}
        for img, pkgs in get_packages(manifests).items()
    }


def get_package_groups(prev: dict[str, Any], curr: dict[str, Any]):
    """Split changed packages into those that changed identically in every image
    and the remainder per image. Takes get_versions() output."""
    diffs = {}
    for img, versions in curr.items():
        old = prev.get(img, {})
        diffs[img] = {
            (pkg, old.get(pkg), versions.get(pkg))
            for pkg in set(old) | set(versions)
            if old.get(pkg) != versions.get(pkg)
        }

    # With a single image there is nothing to share, so it all belongs to that image.
    common = set.intersection(*diffs.values()) if len(diffs) > 1 else set()

    return sorted(c[0] for c in common), {
        img: sorted(c[0] for c in diff - common) for img, diff in diffs.items()
    }


def calculate_changes(pkgs: list[str], prev: dict[str, str], curr: dict[str, str]):
    added = []
    changed = []
    removed = []

    blacklist_ver = set([curr.get(v, None) for v in BLACKLIST_VERSIONS])

    for pkg in pkgs:
        # Clearup changelog by removing mentioned packages
        if pkg in BLACKLIST_VERSIONS:
            continue
        if pkg in curr and curr.get(pkg, None) in blacklist_ver:
            continue
        if pkg in prev and prev.get(pkg, None) in blacklist_ver:
            continue

        if pkg not in prev:
            added.append(pkg)
        elif pkg not in curr:
            removed.append(pkg)
        elif prev[pkg] != curr[pkg]:
            changed.append(pkg)

        blacklist_ver.add(curr.get(pkg, None))
        blacklist_ver.add(prev.get(pkg, None))

    out = ""
    for pkg in added:
        out += PATTERN_ADD.format(name=pkg, version=curr[pkg])
    for pkg in changed:
        out += PATTERN_CHANGE.format(name=pkg, prev=prev[pkg], new=curr[pkg])
    for pkg in removed:
        out += PATTERN_REMOVE.format(name=pkg, version=prev[pkg])
    return out


def get_commits(prev_manifests, manifests, workdir: str):
    try:
        start = next(iter(prev_manifests.values()))["Labels"][
            "org.opencontainers.image.revision"
        ]
        finish = next(iter(manifests.values()))["Labels"][
            "org.opencontainers.image.revision"
        ]

        commits = subprocess.run(
            [
                "git",
                "-C",
                workdir,
                "log",
                "--pretty=format:%H %h %s",
                f"{start}..{finish}",
            ],
            check=True,
            stdout=subprocess.PIPE,
        ).stdout.decode("utf-8")

        out = ""
        for commit in commits.split("\n"):
            if not commit:
                continue
            hash, short, subject = commit.split(" ", 2)

            if subject.lower().startswith("merge"):
                continue

            out += (
                COMMIT_FORMAT.replace("{short}", short)
                .replace("{subject}", subject)
                .replace("{hash}", hash)
                .replace("{owner}", OWNER)
                .replace("{image}", IMAGE_NAME)
            )

        if out:
            return COMMITS_FORMAT.format(commits=out)
        return ""
    except Exception as e:
        print(f"Failed to get commits:\n{e}")
        return ""


def generate_changelog(
    handwritten: str | None,
    target: str,
    pretty: str | None,
    workdir: str,
    tags: dict[str, tuple[str, str]],
    prev_manifests,
    manifests,
):
    versions = get_versions(manifests)
    prev_versions = get_versions(prev_manifests)
    common, others = get_package_groups(prev_versions, versions)

    curr = max(c for _, c in tags.values())
    # Images can differ here: a dispatch may build only one, and a new one has
    # no predecessor.
    prevs = sorted({p for p, c in tags.values() if p != c}) or [curr]

    if not pretty:
        # Generate pretty version since we dont have it
        try:
            finish: str = next(iter(manifests.values()))["Labels"][
                "org.opencontainers.image.revision"
            ]
        except Exception as e:
            print(f"Failed to get finish hash:\n{e}")
            finish = ""
        
        # Remove .0 from curr
        curr_pretty = re.sub(r"\.\d{1,2}$", "", curr)
        # Remove target- from curr
        curr_pretty = re.sub(rf"^[a-z]+-", "", curr_pretty)
        pretty = target.capitalize() + " (F" + curr_pretty
        if finish and target != "main":
            pretty += ", #" + finish[:7]
        pretty += ")"

    title = CHANGELOG_TITLE.format_map(defaultdict(str, tag=curr, pretty=pretty))

    changelog = CHANGELOG_FORMAT

    changelog = (
        changelog.replace("{handwritten}", handwritten if handwritten else HANDWRITTEN_PLACEHOLDER)
        .replace("{target}", target)
        .replace("{prev}", ", ".join(f"`{p}`" for p in prevs))
        .replace("{curr}", curr)
        .replace(
            "{switch}",
            "\n".join(
                f"sudo bootc switch ghcr.io/{OWNER}/{img}:{c}"
                for img, (_, c) in tags.items()
            ),
        )
    )

    for img, pkgs in versions.items():
        old = prev_versions.get(img, {})
        for pkg, v in pkgs.items():
            if pkg not in old or old[pkg] == v:
                changelog = changelog.replace(
                    "{pkgrel:" + pkg + "}", PATTERN_PKGREL.format(version=v)
                )
            else:
                changelog = changelog.replace(
                    "{pkgrel:" + pkg + "}",
                    PATTERN_PKGREL_CHANGED.format(prev=old[pkg], new=v),
                )

    # Drop major-package rows for packages none of the images ship.
    changelog = re.sub(r"^.*\{pkgrel:[^}]*\}.*\n", "", changelog, flags=re.MULTILINE)

    changes = ""
    changes += get_commits(prev_manifests, manifests, workdir)
    if common:
        # Identical in every image, so any one of them has the versions.
        img = next(iter(versions))
        chg = calculate_changes(common, prev_versions.get(img, {}), versions[img])
        if chg:
            changes += COMMON_PAT.format(changes=chg)
    for img, profile in get_images():
        if img not in versions:
            continue
        chg = calculate_changes(others[img], prev_versions.get(img, {}), versions[img])
        if chg:
            changes += OTHER_PAT.format(name=profile.capitalize(), changes=chg)

    changelog = changelog.replace("{changes}", changes)

    return title, changelog


def main():
    import argparse

    global PROFILES, OWNER, IMAGE_NAME

    parser = argparse.ArgumentParser()
    parser.add_argument("target", help="Target branch or tag (e.g., main)")
    parser.add_argument("output", help="Output environment file")
    parser.add_argument("changelog", help="Output changelog file")
    parser.add_argument("--pretty", help="Subject for the changelog")
    parser.add_argument("--workdir", help="Git directory for commits")
    parser.add_argument("--handwritten", help="Handwritten changelog")
    parser.add_argument("--profiles", nargs="+", default=PROFILES, help="Build profiles (<image_name>-<profile> OCI repos)")
    parser.add_argument(
        "--owner",
        default=os.environ.get("GITHUB_REPOSITORY_OWNER", OWNER),
        help="GHCR/GitHub owner (defaults to $GITHUB_REPOSITORY_OWNER)",
    )
    parser.add_argument(
        "--image-name",
        default=os.environ.get("GITHUB_REPOSITORY", "").split("/")[-1] or IMAGE_NAME,
        help="Image base/repo name (defaults to the repo name in $GITHUB_REPOSITORY)",
    )
    args = parser.parse_args()

    PROFILES = args.profiles
    if args.owner:
        OWNER = args.owner
    if args.image_name:
        IMAGE_NAME = args.image_name

    # Remove refs/tags, refs/heads, refs/remotes prefixes
    target = args.target.split('/')[-1]

    # Get manifests for the most recent images
    manifests = get_manifests({img: target for img, _ in get_images()})

    # Find the two most recent stable version tags of each image
    tags = {img: get_tags(manifest) for img, manifest in manifests.items()}
    for img, (prev, curr) in tags.items():
        print(f"{img}: previous tag {prev}, current tag {curr}")

    # Get manifests for the previous versions
    prev_manifests = get_manifests({img: prev for img, (prev, _) in tags.items()})

    # Generate changelog comparing previous to current
    title, changelog = generate_changelog(
        args.handwritten,
        target,
        args.pretty,
        args.workdir,
        tags,
        prev_manifests,
        manifests,
    )

    curr = max(c for _, c in tags.values())

    print(f"Changelog:\n# {title}\n{changelog}")
    print(f"\nOutput:\nTITLE=\"{title}\"\nTAG={curr}")

    with open(args.changelog, "w") as f:
        f.write(changelog)

    with open(args.output, "w") as f:
        f.write(f'TITLE="{title}"\nTAG={curr}\n')


if __name__ == "__main__":
    main()
