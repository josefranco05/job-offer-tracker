"""Remote-job feeds and their registry."""

from __future__ import annotations

from finder.crawl.fetcher import Fetcher
from finder.feeds.base import FeedAdapter
from finder.feeds.config import FeedName, FeedsConfig
from finder.feeds.getonbrd import GetOnBoardFeed
from finder.feeds.hackernews import HackerNewsFeed
from finder.feeds.himalayas import HimalayasFeed
from finder.feeds.jobicy import JobicyFeed
from finder.feeds.remoteok import RemoteOkFeed
from finder.feeds.weworkremotely import WeWorkRemotelyFeed
from finder.sources.base import Clock


def make_feed(
    name: FeedName, fetcher: Fetcher, config: FeedsConfig, *, clock: Clock | None = None
) -> FeedAdapter:
    match name:
        case "himalayas":
            return HimalayasFeed(fetcher, config.himalayas, clock=clock)
        case "getonbrd":
            return GetOnBoardFeed(fetcher, config.getonbrd, clock=clock)
        case "weworkremotely":
            return WeWorkRemotelyFeed(fetcher, config.weworkremotely, clock=clock)
        case "jobicy":
            return JobicyFeed(fetcher, config.jobicy, clock=clock)
        case "remoteok":
            return RemoteOkFeed(fetcher, clock=clock)
        case "hackernews":
            return HackerNewsFeed(fetcher, clock=clock)
