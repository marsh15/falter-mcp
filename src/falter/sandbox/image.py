"""Turn a recipe into a Dockerfile, an image tag and the `docker build` command.

The image is built from an empty context, so nothing from the host reaches it. The build
may use the network and runs the package's install scripts, so it belongs on a disposable
machine. Every recipe string was validated against a strict pattern, which is why they can
be written into the Dockerfile directly.
"""

import hashlib

from falter.sandbox.recipe import Recipe

UNPRIVILEGED = "65532:65532"


def dockerfile(recipe: Recipe) -> str:
    source = recipe.source
    if source.npm:
        install = (
            f"npm install -g --fetch-retries=5 --fetch-timeout=120000 {source.npm}@{source.version}"
        )
    elif source.pip:
        install = "pip install --no-cache-dir --default-timeout=60 --retries=5 " + " ".join(
            [f"{source.pip}=={source.version}", *source.pins]
        )
    else:
        raise ValueError("git sources are not supported yet")
    system = ""
    if recipe.apt:
        system = (
            "RUN apt-get update && apt-get install -y --no-install-recommends "
            f"{' '.join(recipe.apt)} && rm -rf /var/lib/apt/lists/*\n"
        )
    return f"FROM {recipe.base_image}\n{system}RUN {install}\nUSER {UNPRIVILEGED}\n"


def image_tag(recipe: Recipe) -> str:
    """The same recipe always gets the same tag, and any change to the build changes it."""
    digest = hashlib.sha256(dockerfile(recipe).encode()).hexdigest()[:16]
    return f"falter-{recipe.id}:{digest}"


def build_args(recipe: Recipe) -> list[str]:
    """Read the Dockerfile from stdin with no build context."""
    return [
        "docker",
        "build",
        "--tag",
        image_tag(recipe),
        "--label",
        f"falter.recipe={recipe.id}",
        "-",
    ]
