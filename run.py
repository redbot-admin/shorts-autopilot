"""One entry point for every channel:

    python run.py <channel-key> <command> [arg]

Clip commands:  ingest | find [N] | make [N] | remake [NAME] | learn | claims | daily | status
Post commands:  login | whoami | plan | post | thumbs
Dashboard:      python stats.py login <channel-key> | python stats.py build | python stats.py daily

<channel-key> is a folder name under channels/ (it must have a config.json). The scheduled job runs `daily`.
"""
import os
import sys

REPO = os.path.dirname(os.path.abspath(__file__))
POST_CMDS = {"login", "whoami", "plan", "post", "thumbs"}


def main(argv):
    if len(argv) < 2 or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 1
    key, cmd = argv[0], argv[1]
    home = os.path.join(REPO, "channels", key)
    if not os.path.exists(os.path.join(home, "config.json")):
        print(f"no channels/{key}/config.json. Copy channels/example to channels/{key} first (docs/NEW-CHANNEL.md).")
        return 1
    os.environ["CHANNEL_HOME"] = home   # must be set before common/clipper/post are imported
    sys.path.insert(0, REPO)
    if cmd in POST_CMDS:
        import post
        return post.main(argv[1:]) or 0
    import clipper
    clipper.main(argv[1:])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
