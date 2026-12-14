from . import catalog, dashboard, players, scores


def register_all(bp) -> None:
    dashboard.register(bp)
    players.register(bp)
    catalog.register(bp)
    scores.register(bp)
