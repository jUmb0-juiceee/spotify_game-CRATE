import pytest

from verification.apply import project


@pytest.mark.parametrize(("difference", "allowed"), [
    ({}, True),
    ({"discogs_matched": False}, False),
    ({"metadata_risks": ["unresolved_duplicate"]}, False),
    ({"authorship_conflict": True}, False),
    ({"metadata_decision": "exclude"}, False),
    ({"positions": []}, False),
])
def test_metadata_admission_requires_a_corroborated_position(difference, allowed):
    row = {"metadata_decision": "clear", "metadata_risks": [], "discogs_status": "MATCHED",
           "authorship": "confirmed", "authorship_conflict": False, "duplicates": {}, "versions": [],
           "corrections": [], "discogs_matched": True, "canonical": None, "spotify": "SPOTIFY_UNVERIFIED",
           "positions": [{"track": "f27ec8db-af05-4f36-916e-3d57f91ecf5e", "discogs_track_releases": [25],
                          "eligible": True, "authorship": "confirmed",
                          "release": {"secondary": [], "type": "album", "title": "First"}}]}
    _, _, result = project(row | difference)
    assert result is allowed
