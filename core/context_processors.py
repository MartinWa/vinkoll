from .version import REPOSITORY_URL, app_version


def app_info(request):
    """What the footer shows."""
    return {
        "app_version": app_version(),
        "app_repository_url": REPOSITORY_URL,
        "app_releases_url": f"{REPOSITORY_URL}/releases",
    }
