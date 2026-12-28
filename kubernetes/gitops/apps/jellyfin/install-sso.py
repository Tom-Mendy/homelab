"""Install the pinned Jellyfin SSO plugin and seed its Kanidm settings."""

import hashlib
import io
import os
from pathlib import Path
import tempfile
from urllib.request import urlopen
from zipfile import ZipFile

VERSION = "1.12.26.0"
RELEASE = (
    "https://github.com/be-nj/jellyfin-sso/releases/download/"
    f"v{VERSION.rsplit('.', 1)[0]}/jellyfin-sso_{VERSION}.zip"
)
SHA256 = "0a3dd63434ba0da6da934dc8932aad0bbb3327fec66339400e4d081ed83edc43"


def main():
    os.umask(0o077)
    config = Path("/config")
    plugins = config / "plugins"
    plugins.mkdir(exist_ok=True)
    plugin = plugins / f"SSO Authentication_{VERSION}"

    if not plugin.exists():
        with urlopen(RELEASE, timeout=30) as response:
            archive = response.read(4 * 1024 * 1024)
        if hashlib.sha256(archive).hexdigest() != SHA256:
            raise RuntimeError("The Jellyfin SSO release checksum does not match")

        with tempfile.TemporaryDirectory(dir=config) as staging:
            unpacked = Path(staging) / "plugin"
            with ZipFile(io.BytesIO(archive)) as release:
                release.extractall(unpacked)
            unpacked.rename(plugin)

    settings = plugins / "configurations" / "Jellyfin.Plugin.Sso.xml"
    settings.parent.mkdir(exist_ok=True)
    if not settings.exists():
        temporary = settings.with_suffix(".tmp")
        temporary.write_bytes((Path("/defaults") / settings.name).read_bytes())
        temporary.replace(settings)


if __name__ == "__main__":
    main()
