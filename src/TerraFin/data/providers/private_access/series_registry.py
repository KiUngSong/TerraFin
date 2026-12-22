from .series import PrivateSeriesSpec


PRIVATE_SERIES: dict[str, PrivateSeriesSpec] = {
    "cape": PrivateSeriesSpec(
        key="cape",
        display_name="CAPE",
        history_cache_namespace="private_cape_history",
        current_cache_namespace="private_cape_series_current",
    ),
    "fear_greed": PrivateSeriesSpec(
        key="fear-greed",
        display_name="Fear & Greed",
        history_cache_namespace="private_fear_greed_history",
        current_cache_namespace="private_fear_greed_current",
    ),
    "net_breadth": PrivateSeriesSpec(
        key="net-breadth",
        display_name="Net Breadth",
        history_cache_namespace="private_net_breadth_history",
        session_dated=True,
    ),
    "new_highs": PrivateSeriesSpec(
        key="new-highs",
        display_name="52-Week Highs",
        history_cache_namespace="private_new_highs_history",
        current_cache_namespace="private_new_highs_current",
        session_dated=True,
    ),
    "trailing_forward_pe": PrivateSeriesSpec(
        key="trailing-forward-pe-spread",
        display_name="Trailing-Forward P/E Spread",
        history_cache_namespace="private_trailing_forward_pe_history",
    ),
    "dspx": PrivateSeriesSpec(
        key="dspx",
        display_name="Dispersion Index",
        history_cache_namespace="private_dspx_history",
        current_cache_namespace="private_dspx_current",
    ),
}
