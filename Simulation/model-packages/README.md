# Model packages

Model packages are independent folders. A scene references `package.json`; it holds version, ID, GLB filename, mesh index, license, and provenance. Scene position, rotation, camera and time belong to `scenarios`, not to the package.

The current proof accepts one static opaque GLB mesh in meters, with identity node transforms, no external resources, animations or skins. Full satellite body-frame transforms and physical properties will be versioned in the dataset schema stage.

The geometric fixtures were created by BASTION. Their GLB assets and generation data are dedicated under CC0-1.0 (https://creativecommons.org/publicdomain/zero/1.0/). They are verification geometry, not satellite reference models.

Future models may include Earth, star backgrounds, satellites, asteroids, and anomalous objects such as bananas or bicycles. Before import, record exact source, redistribution and dataset-use license, scale, orientation, and fidelity limitations. A free download alone does not establish redistribution permission. Earth and star backgrounds need independent accuracy criteria (reference frame, epoch, texture resolution, catalog provenance).
