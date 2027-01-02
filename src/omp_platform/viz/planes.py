"""Physical frames and topology shared by scalar, vector and comparison plots."""

import numpy as np


def plane_basis(normal):
    n = np.asarray(normal, dtype=float)
    length = np.linalg.norm(n)
    if n.shape != (3,) or not np.isfinite(length) or not length:
        raise ValueError("VIZ_INVALID_NORMAL")
    n = n / length
    axis = np.eye(3)[np.argmin(np.abs(n).round(12))]
    u = axis - axis.dot(n) * n
    u /= np.linalg.norm(u)
    return np.column_stack([u, np.cross(n, u)])


def project(points, vectors=(), normal=None):
    """Use the same oriented basis for displacements and vectors, independent of mesh density."""
    q = np.asarray(points, dtype=float)
    v = np.asarray(vectors, dtype=float)
    if q.ndim != 2 or q.shape[1] not in (2, 3):
        raise ValueError("VIZ_SUPPORT_MISMATCH")
    if q.shape[1] == 2:
        return q, v[:, :2] if v.size else None
    centered = q - q[0]
    if normal is None:
        if not np.ptp(q[:, 2]):
            normal = [0.0, 0.0, 1.0]
        else:
            if np.linalg.matrix_rank(centered) != 2:
                raise ValueError("VIZ_NONPLANAR_CONTOUR")
            normal = np.linalg.svd(centered, full_matrices=False)[2][-1]
            normal *= np.sign(normal[np.argmax(np.abs(normal).round(12))])
    basis = plane_basis(normal)
    residual = centered @ np.cross(*basis.T)
    if np.max(np.abs(residual)) > np.max(np.abs(centered)) * 1e-10:
        raise ValueError("VIZ_NONPLANAR_CONTOUR")
    if v.size and v.shape[1] != 3 and not np.allclose(basis, np.eye(3)[:, :2]):
        raise ValueError("VIZ_VECTOR_DIMENSION")
    return q @ basis, v @ basis[: v.shape[1]] if v.size else None


def triangles(points, faces):
    """Respect concave polygon loops. A fan can create triangles outside the actual face."""
    if all(len(f) == 3 for f in faces):
        return np.array(faces, dtype=int)
    import pyvista as pv

    poly = pv.PolyData(
        np.column_stack([points, np.zeros(len(points))]), faces=[i for f in faces for i in (len(f), *f)]
    )
    tris = poly.triangulate().regular_faces
    if len(tris) != sum(len(f) - 2 for f in faces):
        raise ValueError("VIZ_SUPPORT_MISMATCH")
    return tris


def can_reconstruct(faces, owners, adjacent):
    """Every interior edge must be shared by subfaces of one cell or a real interior neighbour."""
    seen = {}
    for face, owner in zip(faces, owners, strict=True):
        for i, a in enumerate(face):
            key = tuple(sorted((int(a), int(face[i - 1]))))
            if key in seen:
                other = seen[key]
                if other is None or (other != owner and tuple(sorted((owner, other))) not in adjacent):
                    return False
                seen[key] = None
            else:
                seen[key] = owner
    return True
