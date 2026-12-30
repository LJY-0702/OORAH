"""Original BASTION SI two-body/Euler RK4 implementation.

Reference credits C01–C04, authors, exact source locations and versions are in
docs/SOURCE_CREDITS.md. No GMAT, Basilisk, MIT or CSPICE source code is copied.
"""
import math


def cross(a, b):
    return [a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0]]


def multiply(matrix, vector):
    return [sum(a*b for a, b in zip(row, vector)) for row in matrix]


def rk4(state, dt, derivative):
    # C02: AVS Lab Basilisk v2.12.0 getCoefficients classical RK4 tableau.
    if not math.isfinite(dt) or dt <= 0:
        raise ValueError('RK4 step must be finite and positive')
    k1 = derivative(state)
    k2 = derivative([y+dt*k/2 for y, k in zip(state, k1)])
    k3 = derivative([y+dt*k/2 for y, k in zip(state, k2)])
    k4 = derivative([y+dt*k for y, k in zip(state, k3)])
    result = [y+dt*(a+2*b+2*c+d)/6 for y, a, b, c, d in zip(state, k1, k2, k3, k4)]
    if not all(math.isfinite(value) for value in result):
        raise ValueError('Nonfinite RK4 result; reduce step or correct physical inputs')
    return result


def orbit_step(state, dt, mu):
    # C01: NASA/Thinking Systems GMAT PointMassForce derivative equation.
    def derivative(y):
        radius = math.hypot(*y[:3])
        if radius == 0 or not math.isfinite(radius):
            raise ValueError('Point-mass gravity is undefined at the Earth origin')
        acceleration = [-mu*(component/radius)/radius**2 for component in y[:3]]
        return y[3:] + acceleration
    return rk4(state, dt, derivative)


def inertia_solver(matrix):
    """Scaled Cholesky factorization; supports full symmetric positive-definite tensors."""
    scale = max(abs(value) for row in matrix for value in row)
    if not scale or not math.isfinite(scale):
        raise ValueError('Inertia must be finite and positive definite')
    a = [[value/scale for value in row] for row in matrix]
    if any(abs(a[i][j]-a[j][i]) > 1e-10 for i in range(3) for j in range(3)):
        raise ValueError('Inertia must be symmetric')
    lower = [[0.0]*3 for _ in range(3)]
    for i in range(3):
        for j in range(i+1):
            value = a[i][j]-sum(lower[i][k]*lower[j][k] for k in range(j))
            if i == j:
                if value <= 0:
                    raise ValueError('Inertia must be positive definite')
                lower[i][j] = math.sqrt(value)
            else:
                lower[i][j] = value/lower[j][j]

    def solve(vector):
        forward = [0.0]*3
        result = [0.0]*3
        for i in range(3):
            forward[i] = (vector[i]/scale-sum(lower[i][j]*forward[j] for j in range(i)))/lower[i][i]
        for i in range(2, -1, -1):
            result[i] = (forward[i]-sum(lower[j][i]*result[j] for j in range(i+1, 3)))/lower[i][i]
        return result
    return solve


def quaternion_product(a, b):
    # C04: JPL NAIF Hamilton multiplication, reordered scalar-first → xyzw.
    v = cross(a[:3], b[:3])
    return [a[3]*b[i]+b[3]*a[i]+v[i] for i in range(3)] + [a[3]*b[3]-sum(a[i]*b[i] for i in range(3))]


def attitude_step(state, dt, inertia, solve):
    # C03: Peraire/Widnall MIT 16.07 L28 equation (5), zero applied moment.
    # Hamilton active body-to-world: qdot = 1/2 q * [omega_body, 0].
    def derivative(y):
        q, omega = y[:4], y[4:]
        qdot = [value/2 for value in quaternion_product(q, omega+[0.0])]
        torque = cross(omega, multiply(inertia, omega))
        return qdot + solve([-value for value in torque])
    result = rk4(state, dt, derivative)
    norm = math.hypot(*result[:4])
    if norm == 0:
        raise ValueError('Quaternion norm became zero')
    result[:4] = [value/norm for value in result[:4]]
    return result


def rotate(q, vector):
    return quaternion_product(quaternion_product(q, vector+[0.0]), [-q[0], -q[1], -q[2], q[3]])[:3]
