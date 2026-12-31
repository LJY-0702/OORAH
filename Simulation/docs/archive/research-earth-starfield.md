> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# M14 Earth and stellar background evidence

Research date: 2026-10-13. Current module: Decide. Target: small, traceable offline environment assets for Unreal datasets. Completion criterion: authoritative dimensions, downloadable texture, identifiable stellar coordinates and explicit redistribution conditions. Next action: pin downloaded hashes and generate a modest bright-star subset, preserving its license.

## Source-supported: Earth geometry

NGA's [WGS 84 defining-parameter table](https://earth-info.nga.mil/?action=wgs84&dir=wgs84) specifies equatorial semi-major axis `a = 6378137.0 m`, inverse flattening `1/f = 298.257223563`, nominal rotation rate `7.292115e-5 rad/s`, and `GM = 3.986004418e14 m^3/s^2`. Document edition: NGA.STND.0036_1.0.0, 2014-07-08. Use the ellipsoid formula `b=a*(1-1/298.257223563)`; computed polar radius is approximately `6356752.314245179 m` (inference, arithmetic).

An ellipsoid with these dimensions is physical-scale geometry. This alone does not implement ECEF/GCRF alignment, Earth orientation parameters, terrain, atmosphere, or time-specific longitude orientation. Keep any fixed orientation or nominal-rate rotation explicitly in run metadata.

## Source-supported: Blue Marble texture and credit

Selected source: NASA Goddard Blue Marble 2002, land surface / ocean color / sea ice, source record 57730. [Original collection context and creator credits](https://visibleearth.nasa.gov/images/57723/the-blue-marble) describes composited satellite imagery; it is not a measurement of the current date's weather. Existing Visible Earth URLs now sometimes redirect to the replacement Earth Observatory website; the image endpoint remains available.

Direct small asset: [land_ocean_ice_2048.jpg](https://eoimages.gsfc.nasa.gov/images/imagerecords/57000/57730/land_ocean_ice_2048.jpg), 2048 x 1024, HTTP GET verified 200, content type image/jpeg, 266599 bytes on the research date. No large texture download is necessary. Compute SHA-256 when saving; this note does not invent an unmeasured hash.

Credit to preserve: NASA Goddard Space Flight Center; image by Reto Stöckli, enhancements by Robert Simmon; MODIS Land Group, MODIS Science Data Support Team, MODIS Atmosphere Group and MODIS Ocean Group; additional data from USGS EROS and USGS Terrestrial Remote Sensing Flagstaff. Include the source-record link and note any resizing, UV remapping or color changes.

[NASA Images and Media Usage Guidelines](https://www.nasa.gov/nasa-brand-center/images-and-media/), sections NASA Images and Media Usage Guidelines / Non-commercial use / Commercial use / AI applications, permit informational computer graphical simulations under the stated conditions and require source acknowledgment. Third-party copyrighted material is excluded; no third-party copyright notice is identified for this selected NASA mosaic. Do not imply NASA endorsement or treat NASA logos as freely reusable. The permission statement is not a CC0 license: use a named NASA media-policy notice for the texture and preserve the policy link. Dataset and asset redistribution must carry that notice and attribution. This is an adoption inference from those conditions, not a blanket claim covering all NASA files.

## Source-supported: HYG 4.1 stellar catalogue

Author: David Nash / astronexus. [Official HYG README](https://github.com/astronexus/HYG-Database/blob/main/hyg/README.md), sections Versions and Licensing / General content notes / Fields, documents v4.1, CC BY-SA 4.0, epoch and equinox 2000.0, RA in hours, declination in degrees, apparent visual magnitude, and proper-motion fields. HYG combines Hipparcos, Yale Bright Star and Gliese data. Preserve original HYG `id`, `hip`, `hr`, `hd` when present for traceability.

Pinned official GitHub main revision, queried from the repository API: `c7f7f883fe678cc7680169a50ccd7dcc49b060ce`. The repository is archived; newer versions are hosted on Codeberg. Choosing the archived revision is a reproducibility choice, not a claim that it is the newest catalogue.

Downloads:

- [Pinned v4.1 CSV](https://raw.githubusercontent.com/astronexus/HYG-Database/c7f7f883fe678cc7680169a50ccd7dcc49b060ce/hyg/CURRENT/hygdata_v41.csv): official API reports 33932548 bytes. Download once; bundle only the selected subset. This full CSV was not downloaded by this research task.
- [Pinned directory license](https://raw.githubusercontent.com/astronexus/HYG-Database/c7f7f883fe678cc7680169a50ccd7dcc49b060ce/hyg/CURRENT/LICENSE): GET 200 verified, 422 bytes.
- [CC BY-SA 4.0 terms](https://creativecommons.org/licenses/by-sa/4.0/), Attribution and ShareAlike: redistribution and adaptation are allowed with credit, license link, modification notice and corresponding ShareAlike conditions.

Recommended credit: `HYG Database v4.1, David Nash / astronexus, compiled from Hipparcos, Yale Bright Star and Gliese catalogues; CC BY-SA 4.0; subset and rendering by BASTION; source revision c7f7f883fe678cc7680169a50ccd7dcc49b060ce`. Keep the subset under CC BY-SA 4.0. Conservatively preserve the license and credit for generated starfield imagery too; do not silently promise permissively licensed resulting datasets. The exact legal scope of ShareAlike over mixed rendered scenes is not established by this research, so the manifest must expose the source license.

## Inference: simplest bounded renderer model

Select finite positions and `mag <= 6`, excluding catalogue id 0 (Sun). Convert RA hours to radians via `ra*pi/12`, declination degrees via `dec*pi/180`; unit direction is `[cos(dec)*cos(ra), cos(dec)*sin(ra), sin(dec)]`. Use a camera-relative sphere centered on the observer with direction fixed in the selected inertial approximation; camera attitude changes star projection while arbitrary nearby-shell geometry does not introduce parallax. Sorting and preserving catalogue ids makes the subset reproducible.

Use relative intensity `10**(-0.4*(mag-reference_mag))` only as a visual magnitude mapping. Point spread, pixel coverage, exposure, spectral response, noise and tone mapping are renderer assumptions, so catalogue magnitude is not a calibrated pixel flux. Static J2000 directions approximate GCRF for this first stage. Record: no proper-motion propagation from 2000 to 2026, no precession/frame bias correction, no observer aberration/parallax, no extinction model, no variability, no resolved Milky Way or diffuse background. These omissions are unsuitable for precision star-tracker validation. A ten-second clip does not make the accumulated 26-year position offset disappear.

## Source-supported: minimum Earth orientation

The [IAU Numerical Standards fixed-constants table](https://iau-a3.gitlab.io/NSFA/NSFA_fixed.html), Earth Rotation Angle / Notes, defines `ERA = 2*pi*(0.7790572732640 + 1.00273781191135448*(JD_UT1-2451545.0))`, reduced to `[0,2*pi)`. [IAU resolution B1.8](https://iau-a3.gitlab.io/res.html) also states that full ITRS/GCRS transformation requires the celestial and terrestrial intermediate pole, not this one angle alone. [SOFA Earth Attitude cookbook](https://www.iausofa.org/cookbooks) is the official implementation reference.

SOFA algorithm inspection reference: [iauEra00, src/era00.c](https://raw.githubusercontent.com/Starlink/sofa/master/src/era00.c), particularly the Earth rotation angle calculation after splitting the two-part Julian date. This is a code mirror, so prefer the IAU normative formula for independent implementation; do not copy SOFA source while assigning it an unrelated license. Credit IAU 2000 Resolution B1.8 and SOFA `iauEra00` if implementation is informed by that routine, and record any copied code and its exact source separately.

Minimum adoption inference: approximate UT1 with UTC (`dut1_seconds=0`), apply `Rz(+ERA)` to Earth-fixed geometry to approximate celestial orientation, and explicitly approximate CIRS axes by GCRF. Metadata must list no Earth-orientation-parameter lookup, no polar motion, no precession/nutation/frame-bias correction, UTC-as-UT1, and no leap-second handling unless implemented. This is useful for a plausible rotating texture, not precision ECEF/GCRF ground truth.

Parent implementation decision: distribute the HYG subset, derived starfield and demonstration RGB/MP4 conservatively under CC BY-SA 4.0, preserving HYG credit and the independent NASA texture notice in the environment package and output manifest.

## Project-validated download scope

This task confirmed the two small direct GET endpoints above and the official HYG revision/file size. It did not validate generated GLB geometry, Unreal visual appearance, coordinate alignment, physical Earth limb accuracy or pixel flux. Those remain implementation acceptance criteria, not source-supported claims.
