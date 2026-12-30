"""Offline, same-time Solar System states from the pinned DE440s kernel.

Geometric ICRS-aligned SI states; not apparent directions, body orientation,
or a new gravity integrator. References: CONSTELLATION_DESIGN.md evidence cards.
"""
import hashlib
from pathlib import Path

from astropy.time import Time, TimeDelta
from jplephem.spk import SPK

DE440S_SHA256 = "c1c7feeab882263fc493a9d5a5b2ddd71b54826cdf65d8d17a76126b260a49f2"
BODY_CHAINS = {
    "sun": (10, ((0, 10),)),
    "mercury": (199, ((0, 1), (1, 199))),
    "venus": (299, ((0, 2), (2, 299))),
    "earth": (399, ((0, 3), (3, 399))),
    "moon": (301, ((0, 3), (3, 301))),
    "mars": (499, ((0, 4),)),
    "jupiter": (599, ((0, 5),)),
    "saturn": (699, ((0, 6),)),
    "uranus": (799, ((0, 7),)),
    "neptune": (899, ((0, 8),)),
}


class SolarSystem:
    """One kernel handle and epoch; each snapshot can be shared by all consumers."""

    def __init__(self, kernel, epoch_utc, require_centers=()):
        path = Path(kernel).resolve()
        if hashlib.sha256(path.read_bytes()).hexdigest() != DE440S_SHA256:
            raise ValueError("Solar System kernel must match pinned DE440s SHA-256")
        if not isinstance(epoch_utc, str) or not epoch_utc.endswith("Z"):
            raise ValueError("epoch_utc must explicitly end in Z")
        self.epoch_utc = epoch_utc
        self.epoch = Time(epoch_utc.removesuffix("Z"), format="isot", scale="utc")
        for name in require_centers:
            if name not in BODY_CHAINS:
                raise ValueError(f"Unknown required body: {name}")
            _, chain = BODY_CHAINS[name]
            if len(chain) == 1 and name != "sun":
                raise ValueError(f"Exact {name} center unavailable in DE440s; system barycenter is not its center")
        self.kernel = SPK.open(str(path))
        self.start_jd = max(self.kernel[pair].start_jd for _, chain in BODY_CHAINS.values() for pair in chain)
        self.end_jd = min(self.kernel[pair].end_jd for _, chain in BODY_CHAINS.values() for pair in chain)

    def close(self):
        self.kernel.close()

    def snapshot(self, frame_index, fps):
        if type(frame_index) is not int or frame_index < 0 or type(fps) is not int or not 1 <= fps <= 120:
            raise ValueError("Expected nonnegative integer frame_index and integer FPS 1..120")
        elapsed = frame_index / fps
        time = self.epoch + TimeDelta(elapsed, format="sec")
        time.precision = 9
        tdb = time.tdb
        jd = tdb.jd1 + tdb.jd2
        if not self.start_jd <= jd <= self.end_jd:
            raise ValueError("Snapshot time outside pinned DE440s coverage")
        bodies = []
        for name, (body_id, chain) in BODY_CHAINS.items():
            position, velocity = [0.0] * 3, [0.0] * 3
            for pair in chain:
                p, v = self.kernel[pair].compute_and_differentiate(tdb.jd1, tdb.jd2)
                position = [a + float(b) * 1000 for a, b in zip(position, p)]
                velocity = [a + float(b) * 1000 / 86400 for a, b in zip(velocity, v)]
            proxy = len(chain) == 1 and name != "sun"
            bodies.append(dict(body_id=name, represented_naif_id=body_id,
                               ephemeris_target_id=chain[-1][1], center_id=0,
                               center_kind="system_barycenter_proxy" if proxy else "body_center",
                               position_m=position, velocity_m_s=velocity,
                               orientation=dict(status="unavailable", source="No orientation kernel selected; do not infer spin from SPK")))
        result = dict(contract="bastion.celestial_snapshot", schema_version=1,
                      snapshot_id=f"frame-{frame_index:06d}", epoch_utc=self.epoch_utc,
                      frame_index=frame_index, fps=fps, elapsed_s=elapsed,
                      timestamp_utc=time.utc.isot + "Z", time_scale="TDB", jd_tdb=[tdb.jd1, tdb.jd2],
                      frame="ICRS_aligned_SSB", units="SI", bodies=bodies,
                      time_assumptions=["UTC conversion uses bundled leap-second data; future leap seconds are not predicted"],
                      producer=dict(name="bastion-de440s", version="1.0.0", kernel_sha256=DE440S_SHA256),
                      coverage_jd_tdb=[self.start_jd, self.end_jd])
        validate_snapshot(result)
        return result


def validate_snapshot(value):
    """Strict versioned schema plus identity, center and sampling invariants."""
    from contracts.validate import validate
    validate(value, "celestial_snapshot")


def validate_celestial_semantics(value):
    """Called by the shared contract validator after structural/finite validation."""
    if value["producer"]["kernel_sha256"] != DE440S_SHA256 or value["coverage_jd_tdb"] != [2396752.5, 2506352.5]:
        raise ValueError("Snapshot must identify the pinned kernel and actual coverage")
    if value["elapsed_s"] != value["frame_index"] / value["fps"]:
        raise ValueError("Celestial elapsed time must equal frame_index/FPS")
    if value["snapshot_id"] != f"frame-{value['frame_index']:06d}":
        raise ValueError("Celestial snapshot ID must match frame index")
    expected = set(BODY_CHAINS)
    names = [body["body_id"] for body in value["bodies"]]
    if len(names) != len(set(names)) or set(names) != expected:
        raise ValueError("All ten celestial bodies must occur exactly once")
    for body in value["bodies"]:
        body_id, chain = BODY_CHAINS[body["body_id"]]
        proxy = len(chain) == 1 and body["body_id"] != "sun"
        if body["represented_naif_id"] != body_id or body["ephemeris_target_id"] != chain[-1][1] or body["center_kind"] != ("system_barycenter_proxy" if proxy else "body_center"):
            raise ValueError("Ephemeris target/center semantics disagree with pinned kernel")
    jd = sum(value["jd_tdb"])
    if not value["coverage_jd_tdb"][0] <= jd <= value["coverage_jd_tdb"][1]:
        raise ValueError("Snapshot outside kernel coverage")
    time = Time(value["epoch_utc"].removesuffix("Z"), format="isot", scale="utc") + TimeDelta(value["elapsed_s"], format="sec")
    if abs(((jd - time.tdb.jd1) - time.tdb.jd2) * 86400) > 0.0001:
        raise ValueError("TDB date does not match epoch plus elapsed SI seconds")


def barycentric_state(snapshot, geocentric_state):
    """Translate the existing ICRS-aligned geocentric approximation into SSB SI.

    This is deliberately not a full relativistic GCRS/BCRS transformation.
    Preserve the original local state for orbital validation and labels.
    """
    earth = next(body for body in snapshot["bodies"] if body["body_id"] == "earth")
    return dict(position_m=[a + b for a, b in zip(earth["position_m"], geocentric_state["position_m"])],
                velocity_m_s=[a + b for a, b in zip(earth["velocity_m_s"], geocentric_state["velocity_m_s"])],
                frame="ICRS_aligned_SSB", center_id=0,
                approximation="ICRS-aligned geocentric translation; not full relativistic GCRS/BCRS")
