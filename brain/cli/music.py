"""Local-first music preferences and recommendations CLI."""

from typing import Any, Dict, Optional

import typer
from rich.console import Console
from rich.table import Table

from brain.integrations.music.providers.spotify import SpotifyProvider
from brain.integrations.music.recommend import MusicRecommender
from brain.integrations.music.store import MusicStore
from brain.integrations.music.sync import MusicSyncService

app = typer.Typer(help="Manage local-first music preferences and listening history.")
console = Console()


def _get_store() -> MusicStore:
    return MusicStore()


def _get_provider(
    provider_name: str, force_config: Optional[Dict[str, Any]] = None
) -> SpotifyProvider:
    store = _get_store()
    if force_config:
        config = force_config
    else:
        account = store.get_provider_account(provider_name)
        if not account:
            raise typer.Exit(
                f"Provider {provider_name} not connected. Run `sb music connect {provider_name}` first."  # noqa: E501
            )
        config = account["config"]

    if provider_name == "spotify":
        return SpotifyProvider(config)
    else:
        raise typer.Exit(f"Unsupported provider: {provider_name}")


@app.command("connect")
def connect_provider(
    provider: str = typer.Argument(..., help="Currently only 'spotify' is supported."),
):
    """Connect a music provider (e.g. Spotify) via interactive OAuth flow."""
    if provider != "spotify":
        console.print(f"[red]Error:[/red] Provider '{provider}' not supported. Try 'spotify'.")
        raise typer.Exit(1)

    console.print(f"Connecting to [bold cyan]{provider}[/bold cyan]...")
    client_id = typer.prompt("Spotify Client ID")
    client_secret = typer.prompt("Spotify Client Secret", hide_input=True)
    redirect_uri = typer.prompt("Redirect URI", default="http://127.0.0.1:8080/callback")

    config = {"client_id": client_id, "client_secret": client_secret, "redirect_uri": redirect_uri}
    spotify = _get_provider("spotify", config)

    url = spotify.get_auth_url()
    console.print(
        "\n[yellow]Please open the following URL in your browser, authorize, and paste the code from the redirect URL.[/yellow]"  # noqa: E501
    )
    console.print(f"\n[link={url}]{url}[/link]\n")

    code = typer.prompt("Paste the 'code' parameter from the URL")

    try:
        tokens = spotify.exchange_code(code)
        spotify.set_tokens(tokens)

        store = _get_store()
        store.upsert_provider_account(provider, "connected", spotify.get_current_config())
        console.print(f"[green]Successfully connected and saved tokens for {provider}![/green]")
    except Exception as e:
        console.print(f"[red]Failed to authenticate:[/red] {e}")


@app.command("sync")
def sync_data(
    provider: str = typer.Argument(
        None, help="Optional provider to sync. Runs for all connected if missing."
    ),
    person_id: Optional[str] = typer.Option(
        None, "--person-id", help="Link music profile to a person in the people graph."
    ),
):
    """Sync listening history, top items, and derived profile from connected providers."""
    store = _get_store()

    # Resolve graph DB path for people graph integration
    graph_db_path = None
    if person_id:
        try:
            from brain.db.topology import StateDatabase, resolve_db_path

            graph_db_path = resolve_db_path(None, StateDatabase.KNOWLEDGE)
        except Exception:
            pass

    sync_service = MusicSyncService(store, person_id=person_id, graph_db_path=graph_db_path)

    if provider:
        providers_to_sync = [provider]
    else:
        connected = store.list_connected_providers()
        providers_to_sync = [c["provider_name"] for c in connected]
        if not providers_to_sync:
            console.print(
                "[yellow]No connected providers. Run `sb music connect spotify` first.[/yellow]"
            )
            return

    for p in providers_to_sync:
        account = store.get_provider_account(p)
        if not account:
            console.print(f"[yellow]Skipping {p}: not connected.[/yellow]")
            continue

        console.print(f"Syncing [bold cyan]{p}[/bold cyan]...")
        prov_obj = _get_provider(p)
        result = sync_service.sync_provider(prov_obj)

        if result["status"] == "success":
            stats = result.get("stats", {})
            store.upsert_provider_account(p, "connected", prov_obj.get_current_config())

            console.print(f"[green]Sync for {p} complete![/green]")
            console.print(f"  - Top artists fetched: {stats.get('top_artists_fetched')}")
            console.print(f"  - Top tracks fetched: {stats.get('top_tracks_fetched')}")
            console.print(f"  - Recent events fetched: {stats.get('recent_events_fetched')}")
            console.print(f"  - Saved podcasts fetched: {stats.get('saved_shows_fetched', 0)}")
            console.print(f"  - Saved episodes fetched: {stats.get('saved_episodes_fetched', 0)}")
            if stats.get("podcast_error"):
                console.print(
                    "  - [yellow]Podcasts skipped (re-authorize with `sb music connect spotify` for podcast access)[/yellow]"  # noqa: E501
                )
            console.print(f"  - Profile derived: {stats.get('profile_derived')}")
            if stats.get("people_graph_linked"):
                console.print(f"  - People graph: [green]linked to {person_id}[/green]")
        else:
            console.print(f"[red]Sync failed for {p}:[/red] {result.get('message')}")


@app.command("status")
def status():
    """Show the currently connected providers, sync status, and stored entity counts."""
    store = _get_store()
    connected = store.list_connected_providers()

    if not connected:
        console.print(
            "No music providers connected. Run `sb music connect spotify` to get started."
        )
        return

    table = Table(
        "Provider", "Status", "Last Sync", "Tracks", "Artists", "Events", "Podcasts", "Episodes"
    )

    from brain.state.db import get_connection

    for prov in connected:
        pname = prov["provider_name"]
        with get_connection(store.db_path) as conn:
            tracks = conn.execute(
                "SELECT count(*) FROM music_track WHERE provider_name=?", (pname,)
            ).fetchone()[0]
            artists = conn.execute(
                "SELECT count(*) FROM music_artist WHERE provider_name=?", (pname,)
            ).fetchone()[0]
            events = conn.execute(
                "SELECT count(*) FROM music_listening_event WHERE provider_name=?", (pname,)
            ).fetchone()[0]
            shows = conn.execute(
                "SELECT count(*) FROM music_podcast_show WHERE provider_name=?", (pname,)
            ).fetchone()[0]
            episodes = conn.execute(
                "SELECT count(*) FROM music_podcast_episode WHERE provider_name=?", (pname,)
            ).fetchone()[0]

        table.add_row(
            pname,
            prov["status"],
            str(prov.get("last_sync_at") or "N/A"),
            str(tracks),
            str(artists),
            str(events),
            str(shows),
            str(episodes),
        )
    console.print(table)


@app.command("purge")
def purge(provider: str = typer.Argument("spotify", help="Provider to purge.")):
    """Delete all synced music data for a provider from local storage."""
    confirm = typer.confirm(f"Are you sure you want to delete all local {provider} data?")
    if confirm:
        store = _get_store()
        store.purge_provider_data(provider)
        console.print(f"[green]Purged data for {provider}.[/green]")


@app.command("recommend")
def recommend_track(
    mood: str = typer.Argument(None, help="The desired mood or vibe (e.g., 'focus', 'chill')"),
    provider: str = typer.Option("spotify", help="Provider to use"),
):
    """Recommend a track grounded in synced music preferences."""
    store = _get_store()
    recommender = MusicRecommender(store)

    result = recommender.recommend(provider, mood)

    if not result.track:
        console.print(f"[yellow]{result.rationale}[/yellow]")
        return

    console.print(f"🎵 [bold magenta]Recommendation: {result.track.name}[/bold magenta]")

    artists = (
        ", ".join(a.name for a in result.track.artists)
        if result.track.artists
        else "Unknown Artist"
    )
    console.print(f"👤 By: [cyan]{artists}[/cyan]")

    if result.track.uri:
        console.print(f"🔗 URI: [blue]{result.track.uri}[/blue]")

    console.print(f"\n[italic]Rationale: {result.rationale}[/italic]")


@app.command("link-person")
def link_person(
    person_id: str = typer.Argument(..., help="Person node ID from the people graph."),
    provider: str = typer.Option("spotify", help="Provider whose profile to link."),
):
    """Link an existing music profile snapshot to a person in the people graph."""
    store = _get_store()
    profile = store.get_latest_profile_snapshot(provider)
    if not profile:
        console.print(f"[red]No profile for {provider}. Run `sb music sync` first.[/red]")
        raise typer.Exit(1)

    try:
        from brain.db.topology import StateDatabase, resolve_db_path
        from brain.graph.people import PeopleGraphService

        graph_db = resolve_db_path(None, StateDatabase.KNOWLEDGE)
        pgs = PeopleGraphService(graph_db)
        result = pgs.sync_from_music_profile(
            person_id=person_id,
            provider_name=provider,
            profile=profile,
        )
    except Exception as e:
        console.print(f"[red]Failed to link:[/red] {e}")
        raise typer.Exit(1)

    if result.get("linked"):
        console.print(f"[green]Linked {provider} profile to person {person_id}[/green]")
        console.print(f"  - Genres: {', '.join(result.get('top_genres', []))}")
        console.print(f"  - Vibe: {result.get('recent_vibe')}")
        console.print(f"  - Graph node: {result.get('music_node_id')}")
    else:
        console.print(f"[yellow]Could not link: {result.get('error', 'unknown')}[/yellow]")


@app.command("podcasts")
def podcasts(
    provider: str = typer.Option("spotify", help="Provider to query"),
    limit: int = typer.Option(20, help="Max episodes to show"),
):
    """Show saved podcast shows and recent episodes."""
    store = _get_store()
    shows = store.get_saved_shows(provider)

    if not shows:
        console.print(
            f"[yellow]No podcasts synced for {provider}. Run `sb music sync` first.[/yellow]"
        )
        return

    show_table = Table(
        "#", "Podcast", "Publisher", "Episodes", title=f"Saved Podcasts ({provider})"
    )
    for i, s in enumerate(shows, 1):
        show_table.add_row(str(i), s.name, s.publisher or "-", str(s.total_episodes or "-"))
    console.print(show_table)

    episodes = store.get_recent_episodes(provider, limit=limit)
    if episodes:
        console.print()
        ep_table = Table("Released", "Episode", "Show", "Duration", title="Recent Episodes")
        # Build show name lookup
        show_names = {s.show_id: s.name for s in shows}
        for ep in episodes:
            dur = f"{ep.duration_ms // 60000}m" if ep.duration_ms else "-"
            ep_table.add_row(
                ep.release_date or "-",
                ep.name[:60],
                show_names.get(ep.show_id, ep.show_id)[:30],
                dur,
            )
        console.print(ep_table)


@app.command("history")
def history(
    provider: str = typer.Option("spotify", help="Provider to query"),
    limit: int = typer.Option(20, help="Number of recent events to show"),
):
    """Show recent listening history."""
    store = _get_store()
    events = store.get_recent_listening(provider, limit=limit)

    if not events:
        console.print(
            f"[yellow]No listening history for {provider}. Run `sb music sync` first.[/yellow]"
        )
        return

    table = Table(
        "Played At", "Track", "Artist(s)", "Album", title=f"Recent Listening ({provider})"
    )
    for ev in events:
        artists = ", ".join(a.name for a in ev.track.artists) if ev.track.artists else "Unknown"
        table.add_row(
            ev.played_at[:19].replace("T", " "),
            ev.track.name,
            artists,
            ev.track.album_name or "-",
        )
    console.print(table)


@app.command("top")
def top_items(
    kind: str = typer.Argument("tracks", help="'tracks' or 'artists'"),
    provider: str = typer.Option("spotify", help="Provider to query"),
    limit: int = typer.Option(10, help="Number of items to show"),
):
    """Show your top tracks or artists from the latest profile snapshot."""
    store = _get_store()
    profile = store.get_latest_profile_snapshot(provider)

    if not profile:
        console.print(f"[yellow]No profile for {provider}. Run `sb music sync` first.[/yellow]")
        return

    kind_lower = kind.lower()
    if kind_lower not in ("tracks", "artists"):
        console.print("[red]Kind must be 'tracks' or 'artists'.[/red]")
        raise typer.Exit(1)

    if kind_lower == "tracks":
        items = profile.get("top_tracks", [])[:limit]
        table = Table("#", "Track", "Album", title=f"Top Tracks ({provider})")
        for i, t in enumerate(items, 1):
            table.add_row(str(i), t.get("name", "?"), t.get("album", "-"))
    else:
        items = profile.get("top_artists", [])[:limit]
        table = Table("#", "Artist", "Genres", title=f"Top Artists ({provider})")
        for i, a in enumerate(items, 1):
            genres = ", ".join(a.get("genres", [])[:3]) or "-"
            table.add_row(str(i), a.get("name", "?"), genres)

    console.print(table)

    # Show top genres summary
    top_genres = profile.get("top_genres", [])[:5]
    if top_genres:
        console.print(f"\n[dim]Top genres: {', '.join(top_genres)}[/dim]")
    vibe = profile.get("recent_vibe", "mixed")
    console.print(f"[dim]Current vibe: {vibe}[/dim]")


@app.command("debug-profile")
def debug_profile(provider: str = typer.Argument("spotify")):
    """Print the raw derived profile snapshot for a provider."""
    store = _get_store()
    profile = store.get_latest_profile_snapshot(provider)
    if not profile:
        console.print(f"[red]No profile found for {provider}. Run `sb music sync` first.[/red]")
        return

    import json

    from rich.json import JSON

    console.print(JSON(json.dumps(profile)))


def register(main_app: typer.Typer) -> None:
    main_app.add_typer(app, name="music", help="Manage local-first music preferences.")
