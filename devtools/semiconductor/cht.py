# Responsibility: Solve a built conjugate mesh and say whether the mesh held up, from outside.
# Boundaries: a measuring instrument for meshes. Nothing here is plumbed into the platform.
"""RUN A CONJUGATE SOLVE ON A FINISHED MESH, TO JUDGE THE MESH.

WHY A SOLVER AT ALL, WHEN THE PLATFORM DELIVERS MESHES. Because every geometric check a mesh can be
given passes on meshes that cannot be solved. We have the receipts: a coolant region in 15
disconnected islands passed every bar `checkMesh` has and died in the preconditioner, and a sealed
coolant region passed them too and died the same way. Conformal face counts, volume within a
fraction of a per cent, "Mesh OK" on both regions - all true, all of it, on a mesh no solver would
touch.

So this is an INSTRUMENT, not a feature. It lives in devtools and nothing in `src/` imports it. It
exists to answer one question - did the mesh hold up - and the answer is only worth having because
it is independent of everything the mesher's own checks assert.

WHAT MAKES IT A TEST RATHER THAN A DEMO. Heat is put in at a known rate: a fixed POWER in watts
on a named face, so Q_in is exactly the number that was asked for, whatever area the mesh gave that
face. At steady state the same watts have to leave through the coolant, and three independent
readings of that number have to agree:

    Q_in            the watts asked for                from the boundary condition
    Q_solid         integrated flux, solid side        from the solid's interface patch
    Q_fluid         integrated flux, fluid side        from the fluid's interface patch
    Q_coolant       mdot x Cp x (T_out - T_in)         from the mass flux and bulk temperatures

WATTS RATHER THAN W/m2, which is the difference between a target and a coincidence. The heat was
imposed as a flux until 2026-12-17, and `mode flux` makes Q_in the mesh's OWN heated area times q -
so two resolutions of one part are handed different amounts of heat and `dT = Q/(mdot*Cp)` is not a
number either of them can be scored against. The staircasing that does it is measured below, on the
inlet: at 2 cells across, 37.9% of the inlet area went away. The heated face staircases the same
way. Under `mode power` OpenFOAM divides Q by the patch area itself, so the watts in are the watts
asked for and `heatedArea` is a diagnostic rather than a factor in the answer.

Q_solid against Q_fluid tests the COUPLING: a conformal interface that is not actually transferring
what it says it is shows up as a gap here and nowhere else. Q_in against Q_solid tests whether the
solid conserves energy on this mesh. Q_coolant against Q_in tests the whole chain.

WHAT IT DOES NOT TEST IS ACCURACY, and that was measured rather than reasoned about. The same part
at 2 cells across, 27.5% short of its CAD on coolant volume, closed all four readings to 0.00% and
reported a mesh that held up. It is right to: energy conservation is a property of the
discretisation, and watts in equal watts out on any closed mesh, correct or not.

Where the resolution error goes instead is the PORT AREA, and from there into the answer. Measured
on unit_cell_100um, 2026-10-22:

    cells across    inlet area      mass flow        coolant rise    energy balance
         2          5.368e-08 m2    5.529e-05 kg/s      32.66 K          0.00%
         5          8.650e-08 m2    8.909e-05 kg/s      20.18 K          0.42%

The coarse mesh staircased 37.9% of the inlet away, so 37.9% less coolant flows at the same inlet
velocity, so the same 6.5 W warms it by 61.8% more. 1/(1 - 0.379) is 1.610 and the measured rise
ratio is 1.618: the arithmetic closes. That is a 62% error in the one number a customer asks for,
on a mesh whose energy balance is perfect.

So this harness answers "is this mesh self-consistent and solvable", and the port areas and the
coolant rise answer "is it converged". Both are printed, and `writeArea true` on the port readings
is there for exactly this reason.

Everything is read from the .dat files OpenFOAM's function objects write, never scraped from the
console log, because the log's wording is version-dependent and the .dat columns are not.
"""
from __future__ import annotations

import math
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

#: The two region names the conjugate build produces. Imported rather than retyped would be
#: better, but this module is deliberately standalone: it must not drag `src/` onto the path.
FLUID = "fluid"
SOLID = "solid"
#: The third region the body-fitted engine builds: the die, inside the plate.
CHIP = "chip"
FLUID_TO_SOLID = "fluid_to_solid"
SOLID_TO_FLUID = "solid_to_fluid"

#: Every patch `splitMeshRegions` makes for an interface is named `<mine>_to_<theirs>`, so one test
#: covers all of them and a region gaining a neighbour needs no new constant. The two names above
#: are kept because they are the two-region case and they are referred to by name elsewhere.
_TO = "_to_"


def is_interface(patch: str, region: str) -> bool:
    """Is this patch of `region` a conformal interface onto another region?

    WHY NOT A LIST OF KNOWN NAMES. The two-region version tested `patch == FLUID_TO_SOLID`, which
    is correct for two regions and silently wrong for three: the fluid of a part whose coolant
    touches the die has a `fluid_to_chip` patch, that test does not match it, and it falls to the
    `else` branch and becomes an ADIABATIC WALL. The run then converges, conserves mass, and
    reports a part cooled through an interface that was carrying nothing. Nothing else in the audit
    would catch it, because the watts that went missing never entered the fluid in the first place.
    """
    return patch.startswith(region + _TO)


def neighbour_of(patch: str, region: str) -> str:
    """Which region is on the other side of `patch`. Only meaningful if `is_interface`."""
    return patch[len(region) + len(_TO):]


class SolveError(RuntimeError):
    """A solve that could not be set up or could not be read."""


# #
# the physics, declared once
# #
@dataclass(frozen=True)
class Coolant:
    """Water with 25% propylene glycol near 300 K, which is what a cold plate actually runs.

    `const` transport in OpenFOAM takes mu and Pr and works kappa out as Cp*mu/Pr, so Pr is
    derived here from the conductivity rather than quoted, and the conductivity is the number
    anyone would want to check.
    """

    name: str = "water + 25% propylene glycol"
    rho: float = 1030.0          # kg/m3
    cp: float = 3600.0           # J/kg/K
    mu: float = 2.5e-3           # Pa s
    kappa: float = 0.42          # W/m/K
    mol_weight: float = 18.0     # g/mol, carried only because the thermo model asks for it

    @property
    def prandtl(self) -> float:
        return self.cp * self.mu / self.kappa

    def reynolds(self, velocity: float, hydraulic_diameter_m: float) -> float:
        return self.rho * velocity * hydraulic_diameter_m / self.mu


@dataclass(frozen=True)
class Metal:
    """Silicon, as the die and the channel walls.

    The defaults are silicon because that is what the two-region unit cells were, and changing a
    default silently changes every past comparison. `COPPER` is below, named, for the plate.
    """

    name: str = "silicon"
    rho: float = 2329.0
    cp: float = 705.0
    kappa: float = 148.0
    mol_weight: float = 28.09


#: Silicon, as the die. The same numbers as the `Metal` defaults, named so a spec reads honestly.
SILICON = Metal()

#: Copper, as the cold plate. A Corintis plate is copper and the die is silicon, so a plate run
#: that calls everything "silicon" is out by a factor of 2.7 on the conductivity that carries the
#: heat from the die to the coolant - 401 against 148 W/m/K. That is not a rounding error in a
#: conjugate problem: it is most of the thermal resistance between the two.
COPPER = Metal(name="copper", rho=8960.0, cp=385.0, kappa=401.0, mol_weight=63.55)


@dataclass(frozen=True)
class Solid:
    """One solid region and what it is made of."""

    name: str
    metal: Metal = field(default_factory=Metal)


@dataclass(frozen=True)
class SolveSpec:
    """Everything a run needs beyond the mesh itself."""

    inlet: str
    outlet: str
    #: The face heat is put in through. Chip-side by convention, and reported either way so that a
    #: part built the other way up is noticed rather than silently cooled from the wrong side.
    heated_face: str = "zmin"
    #: The block face the INLET PATCH lies on, when the patch is not named after one.
    #:
    #: On a unit cell the inlet is a block face and `inlet` is `xmin`, which says both which patch
    #: and which way the coolant goes. On a plate the engine leaves the whole outer boundary as one
    #: patch, so the run cuts `inlet` and `outlet` out of `domain_box` and the patch name carries
    #: no direction at all. This is where the direction goes instead.
    #:
    #: EMPTY MEANS THE PATCH NAME IS THE FACE, which is every run before the plate. It is not
    #: defaulted to an axis: a velocity pointing out of the inlet gives a run that converges to
    #: coolant flowing backwards with a plausible-looking temperature rise, so the direction is
    #: either said or refused, never assumed.
    inlet_axis: str = ""
    #: WHICH solid region `heated_face` belongs to. With one solid this is that solid and there is
    #: nothing to choose. With three regions it matters and guessing is not safe: `domain_box` is a
    #: patch on the fluid, on the chip AND on the plate, because the engine leaves the whole outer
    #: boundary as one patch and the split hands each region the faces it owns. A flux written onto
    #: the wrong region's `domain_box` heats the plate's outside instead of the die and still
    #: converges.
    heated_region: str = SOLID
    inlet_velocity: float = 1.0          # m/s
    #: THE HEAT IN, IN WATTS, imposed as `mode power` on `heated_face`.
    #:
    #: This was `heat_flux`, in W/m2, until 2026-12-17. A flux makes Q_in the mesh's own area times
    #: q, so the same part at two resolutions is given two different amounts of heat and the
    #: coolant's expected rise is not a fixed target. The watts are now the input and the area is
    #: an output.
    #:
    #: THERE IS NO SAFE DEFAULT the way 1e6 W/m2 was one. A flux is a property of the duty and
    #: carries across parts; the same watts on a different face is a different flux, so a
    #: defaulted power silently heats one part correctly and another by an arbitrary amount.
    #: `write_case` refuses 0 rather than solving it, and a caller still passing `heat_flux` fails
    #: on the keyword instead of quietly getting this default.
    heat_power: float = 0.0              # W
    inlet_temperature: float = 300.0     # K
    iterations: int = 200
    coolant: Coolant = field(default_factory=Coolant)
    metal: Metal = field(default_factory=Metal)
    #: How far the four readings of the heat may disagree before the mesh is not trusted. A steady
    #: SIMPLE run stopped at a fixed iteration count is never exactly converged, so some gap is the
    #: solver's and not the mesh's; 5% is loose enough not to blame the mesh for that and tight
    #: enough that a staircased wetted area shows.
    heat_tol: float = 0.05
    #: The solid regions, in the order `regionProperties` should list them, each with its own
    #: material. EMPTY MEANS THE TWO-REGION CASE: one region called `solid`, made of `metal`. That
    #: default is what every run before three regions existed was, and it has to keep meaning
    #: exactly that or the comparisons against those runs stop being comparisons.
    solids: tuple = ()
    #: Every region of the mesh and the patches it has, as ((region, (patch, ...)), ...). A tuple
    #: of tuples rather than a dict so the spec stays frozen and comparable.
    #:
    #: EMPTY MEANS THE TWO-REGION SHAPE, exactly as before three regions existed. Set, it is the
    #: only thing the heat objects are written from, so every writer sees the same map and a
    #: controlDict rewritten mid-run cannot come back with a different audit than it started with.
    region_patches: tuple = ()
    #: Ranks to solve on.
    #:
    #: THE SOLVER SCALES AND THE MESHER DOES NOT, and keeping the two straight matters. cfMesh was
    #: measured here saturating around four cores at 2.5x, with MPI buying nothing at all and
    #: changing the mesh when it was used. None of that applies to a CHT solve: it is a
    #: domain-decomposed linear solve, which is what MPI is for. Serial, one iteration of a 1.2 M
    #: cell conjugate case took 4.6 s, so a converged answer was two hours away and no sweep was
    #: ever going to happen.
    cores: int = 8

    @property
    def patch_map(self) -> dict:
        return {r: list(ps) for r, ps in self.region_patches}

    @property
    def solid_regions(self) -> tuple:
        """The solid regions this run has, resolved. One `solid` of `metal` if none were given."""
        return self.solids or (Solid(SOLID, self.metal),)

    def metal_of(self, region: str) -> Metal:
        for s in self.solid_regions:
            if s.name == region:
                return s.metal
        raise SolveError(
            f"nothing in this spec says what region {region} is made of; it has "
            f"{[s.name for s in self.solid_regions]}")


# #
# writing the case
# #
def _head(cls: str, obj: str, location: str | None = None) -> str:
    loc = f'    location    "{location}";\n' if location else ""
    return ("FoamFile\n{\n    version     2.0;\n    format      ascii;\n"
            f"    class       {cls};\n{loc}    object      {obj};\n}}\n\n")


_AXIS = {"xmin": (0, -1), "xmax": (0, 1), "ymin": (1, -1), "ymax": (1, 1),
         "zmin": (2, -1), "zmax": (2, 1)}


def inlet_vector(face: str, speed: float) -> tuple[float, float, float]:
    """The inlet velocity, pointing INTO the part.

    Signs here are the one thing that is wrong silently: a velocity pointing out of the inlet gives
    a run that converges beautifully to coolant flowing backwards, and the temperature rise comes
    out plausible because the energy equation does not care which way round the ends are.
    """
    if face not in _AXIS:
        raise SolveError(
            f"{face!r} is not a block face, so nothing here says which way the coolant goes "
            f"through it. Name the face it lies on in `inlet_axis` - one of {sorted(_AXIS)} - "
            "rather than leaving the direction to be guessed from a patch name.")
    axis, sign = _AXIS[face]
    v = [0.0, 0.0, 0.0]
    v[axis] = -sign * abs(speed)
    return tuple(v)  # type: ignore[return-value]


def _boundary_field(entries: dict[str, str]) -> str:
    out = ["boundaryField\n{"]
    for patch, body in entries.items():
        out.append(f"    {patch}\n    {{\n{body}    }}")
    out.append("}\n")
    return "\n".join(out)


#: WHAT EVERY COUPLED SIDE CARRIES BESIDES ITS OWN `kappaMethod`, written out rather than
#: defaulted, and written ONCE so the sides cannot drift apart.
#:
#: `qrNbr` and `qr` name the radiative flux field on each side. There is no radiation model in this
#: case, so both are `none` - and OpenFOAM agrees: the heated face's
#: `externalWallHeatFluxTemperature`, which this file did not write `qr` for either, came back as
#: `qr none` in `runs/unit_cell_100um-4across/processor2/500/solid/T`. The default is what we
#: want and saying it costs nothing.
#:
#: `useImplicit false` IS NOT CONFIRMABLE THE SAME WAY, and the honest note matters more than the
#: entry. The coupled condition echoes neither it nor `qrNbr` nor even `Tnbr` back into a written
#: time directory, and the mesh image ships OpenFOAM 2412 as binaries with no source, so the
#: default cannot be read off a finished run or off the code from here.
#:
#: What IS known: `coupledEnergyField` + `useImplicit` destroyed a converged solution on this
#: project once, and the validated three-region template carries `useImplicit false` on every
#: coupled side, through this same OpenFOAM 2412, and scored 14 of 14 on the frozen gate with
#: energy closing to -0.00014%. So `false` is the value every result here was obtained under, and
#: writing it is safe in both directions: a no-op if the default is already false, and the
#: known-good mode if it ever is not.
COUPLED_EXPLICIT = ("        qrNbr           none;\n"
                    "        qr              none;\n"
                    "        useImplicit     false;\n")


def fluid_T(spec: SolveSpec, patches: list[str]) -> str:
    coupled = ("        type            compressible::turbulentTemperatureRadCoupledMixed;\n"
               "        Tnbr            T;\n"
               "        kappaMethod     fluidThermo;\n"
               + COUPLED_EXPLICIT
               + f"        value           uniform {spec.inlet_temperature};\n")
    entries: dict[str, str] = {}
    for p in patches:
        if p == spec.inlet:
            entries[p] = f"        type            fixedValue;\n        value           uniform {spec.inlet_temperature};\n"
        elif p == spec.outlet:
            entries[p] = (f"        type            inletOutlet;\n"
                          f"        inletValue      uniform {spec.inlet_temperature};\n"
                          f"        value           uniform {spec.inlet_temperature};\n")
        elif is_interface(p, FLUID):
            # Any `fluid_to_*`, not just `fluid_to_solid`. See `is_interface` for what the narrow
            # test costs on a three-region mesh.
            entries[p] = coupled
        else:
            entries[p] = "        type            zeroGradient;\n"
    return (_head("volScalarField", "T", "0/fluid")
            + "dimensions      [0 0 0 1 0 0 0];\n"
            + f"internalField   uniform {spec.inlet_temperature};\n\n"
            + _boundary_field(entries))


def fluid_U(spec: SolveSpec, patches: list[str]) -> str:
    vx, vy, vz = inlet_vector(spec.inlet_axis or spec.inlet, spec.inlet_velocity)
    entries: dict[str, str] = {}
    for p in patches:
        if p == spec.inlet:
            entries[p] = ("        type            fixedValue;\n"
                          f"        value           uniform ({vx} {vy} {vz});\n")
        elif p == spec.outlet:
            entries[p] = ("        type            pressureInletOutletVelocity;\n"
                          "        value           uniform (0 0 0);\n")
        else:
            entries[p] = "        type            noSlip;\n"
    return (_head("volVectorField", "U", "0/fluid")
            + "dimensions      [0 1 -1 0 0 0 0];\n"
            + "internalField   uniform (0 0 0);\n\n"
            + _boundary_field(entries))


def fluid_p_rgh(spec: SolveSpec, patches: list[str]) -> str:
    entries: dict[str, str] = {}
    for p in patches:
        if p == spec.outlet:
            # The ONLY place pressure is pinned. Without it nothing fixes the level, the matrix is
            # singular and the run dies in the preconditioner - which is exactly how a sealed
            # coolant region fails, and why the mesher now refuses one.
            entries[p] = ("        type            fixedValue;\n"
                          "        value           uniform 0;\n")
        else:
            entries[p] = ("        type            fixedFluxPressure;\n"
                          "        value           uniform 0;\n")
    return (_head("volScalarField", "p_rgh", "0/fluid")
            + "dimensions      [1 -1 -2 0 0 0 0];\n"
            + "internalField   uniform 0;\n\n"
            + _boundary_field(entries))


def _uniform_pressure(location: str, patches: list[str]) -> str:
    """A `p` field that is uniform and calculated everywhere.

    Both regions need one and neither uses it directly: the fluid's is derived from p_rgh, and
    nothing in the metal varies with pressure at all. But `heRhoThermo` and `heSolidThermo` both
    look enthalpy and density up against pressure like any other thermo, so the field has to be
    there. A missing `0/solid/p` is the first error a hand-built CHT case gives you.
    """
    entries = {p: "        type            calculated;\n        value           uniform 1e5;\n"
               for p in patches}
    return (_head("volScalarField", "p", location)
            + "dimensions      [1 -1 -2 0 0 0 0];\n"
            + "internalField   uniform 1e5;\n\n"
            + _boundary_field(entries))


def fluid_p(spec: SolveSpec, patches: list[str]) -> str:
    return _uniform_pressure("0/fluid", patches)


def solid_T(spec: SolveSpec, patches: list[str], region: str = SOLID) -> str:
    entries: dict[str, str] = {}
    heated_here = region == spec.heated_region
    for p in patches:
        if is_interface(p, region):
            # EVERY interface this region has, which on a plate is two: `solid_to_fluid` carries
            # the heat out to the coolant and `solid_to_chip` carries it in from the die. Coupling
            # one and walling the other is the failure `is_interface` exists to stop.
            entries[p] = ("        type            compressible::turbulentTemperatureRadCoupledMixed;\n"
                          "        Tnbr            T;\n"
                          "        kappaMethod     solidThermo;\n"
                          + COUPLED_EXPLICIT
                          + f"        value           uniform {spec.inlet_temperature};\n")
        elif heated_here and p == spec.heated_face:
            # A FIXED POWER, and that choice is what makes this a test. Hold the face at a
            # temperature instead and Q_in becomes an output of the mesh, which is the thing being
            # measured: there is nothing left to check against.
            #
            # AND WATTS RATHER THAN A FLUX. `mode flux` imposes q and lets Q_in be q times whatever
            # area the mesh gave this face, so every mesh in a ladder is handed a different amount
            # of heat and `dT = Q/(mdot*Cp)` is not a target any of them can be scored against. The
            # heated face staircases exactly as the inlet does, and the inlet's staircasing is
            # measured in this file's header: 37.9% of the area gone at 2 cells across. `mode
            # power` has OpenFOAM divide Q by the patch area itself, so the watts in are the watts
            # asked for on every mesh, and `heatedArea` below reports what flux that came out as.
            entries[p] = ("        type            externalWallHeatFluxTemperature;\n"
                          "        mode            power;\n"
                          f"        Q               {spec.heat_power:.10g};\n"
                          "        kappaMethod     solidThermo;\n"
                          # Written out rather than defaulted, which is what the validated template
                          # carries: there is no radiation model in this case, and an absent `qr`
                          # is only equivalent to `none` by default.
                          "        qr              none;\n"
                          f"        value           uniform {spec.inlet_temperature};\n")
        else:
            entries[p] = "        type            zeroGradient;\n"
    return (_head("volScalarField", "T", f"0/{region}")
            + "dimensions      [0 0 0 1 0 0 0];\n"
            + f"internalField   uniform {spec.inlet_temperature};\n\n"
            + _boundary_field(entries))


def solid_p(spec: SolveSpec, patches: list[str], region: str = SOLID) -> str:
    return _uniform_pressure(f"0/{region}", patches)


def region_properties(solids: tuple = (SOLID,)) -> str:
    """The one file that says which regions exist and which of them are fluid.

    A region present in `constant/` and ABSENT HERE is not solved and not warned about: the mesh
    carries it, the solver steps over it, and the heat that should have crossed it goes nowhere.
    On a three-region plate that is the whole die. So this is written from the regions the mesh
    actually has, never from a default.
    """
    names = " ".join(solids)
    return (_head("dictionary", "regionProperties", "constant")
            + f"regions\n(\n    fluid       ({FLUID})\n    solid       ({names})\n);\n")


def gravity() -> str:
    """Zero. A microchannel at a metre a second is forced convection by four orders of magnitude,
    and zero gravity removes the buoyancy coupling between p_rgh and T along with its own failure
    modes. The solver still asks for the file."""
    return (_head("uniformDimensionedVectorField", "g", "constant")
            + "dimensions      [0 1 -2 0 0 0 0];\nvalue           (0 0 0);\n")


def fluid_thermo(c: Coolant) -> str:
    return (_head("dictionary", "thermophysicalProperties", "constant/fluid")
            + "thermoType\n{\n"
            "    type            heRhoThermo;\n    mixture         pureMixture;\n"
            "    transport       const;\n    thermo          hConst;\n"
            "    equationOfState rhoConst;\n    specie          specie;\n"
            "    energy          sensibleEnthalpy;\n}\n\n"
            "mixture\n{\n"
            f"    specie          {{ molWeight {c.mol_weight}; }}\n"
            f"    equationOfState {{ rho {c.rho}; }}\n"
            f"    thermodynamics  {{ Cp {c.cp}; Hf 0; }}\n"
            f"    transport       {{ mu {c.mu}; Pr {c.prandtl:.6g}; }}\n"
            "}\n")


def solid_thermo(m: Metal, region: str = SOLID) -> str:
    return (_head("dictionary", "thermophysicalProperties", f"constant/{region}")
            + "thermoType\n{\n"
            "    type            heSolidThermo;\n    mixture         pureMixture;\n"
            "    transport       constIso;\n    thermo          hConst;\n"
            "    equationOfState rhoConst;\n    specie          specie;\n"
            "    energy          sensibleEnthalpy;\n}\n\n"
            "mixture\n{\n"
            f"    specie          {{ molWeight {m.mol_weight}; }}\n"
            f"    equationOfState {{ rho {m.rho}; }}\n"
            f"    thermodynamics  {{ Cp {m.cp}; Hf 0; }}\n"
            f"    transport       {{ kappa {m.kappa}; }}\n"
            "}\n")


def turbulence() -> str:
    """Laminar, and not as a simplification. Re comes out near 70 in a 100 um channel at a metre a
    second, two orders below transition, so a turbulence model here would be inventing physics and
    dragging in wall functions whose first-cell requirements have nothing to do with this mesh."""
    return (_head("dictionary", "turbulenceProperties", "constant/fluid")
            + "simulationType  laminar;\n")


def fv_schemes(region: str) -> str:
    """Upwind convection on purpose.

    The question is whether the mesh solves and conserves energy, not how little numerical
    diffusion can be achieved on it. Upwind converges on cell shapes a higher-order scheme would
    oscillate on, so a failure here is the mesh's and not the scheme's. The one explicit entry is
    the stress term, which has no convecting flux and needs plain interpolation.
    """
    body = ("ddtSchemes      { default steadyState; }\n\n"
            "gradSchemes     { default Gauss linear; }\n\n"
            "divSchemes\n{\n    default         bounded Gauss upwind;\n"
            "    div(((rho*nuEff)*dev2(T(grad(U))))) Gauss linear;\n}\n\n"
            "laplacianSchemes { default Gauss linear corrected; }\n\n"
            "interpolationSchemes { default linear; }\n\n"
            "snGradSchemes   { default corrected; }\n")
    return _head("dictionary", "fvSchemes", f"system/{region}") + body


#: What counts as converged, per equation, read off the initial residuals in the log.
#:
#: JUDGED HERE AND NOT BY THE SOLVER, because `chtMultiRegionSimpleFoam` does not take a
#: `residualControl`. It has no `simpleControl` in it at all - the binary has no such symbol - so
#: it runs to endTime whatever the residuals do. A `residualControl` block in its fvSolution is
#: read by nobody and refused by nobody, which is the worst of both: it looks like the run is
#: stopping when it is finished, and nothing is checking.
#:
#: So the iteration count is a CAP and convergence is a measurement taken afterwards. A field is
#: matched by the longest target name it starts with, which is how Ux, Uy and Uz are all held to
#: U's target.
RESIDUAL_TARGETS: dict[str, float] = {"p_rgh": 1.0e-5, "U": 1.0e-5, "h": 1.0e-6}
#: For an equation nobody named a target for.
RESIDUAL_DEFAULT = 1.0e-5


def residual_target(field: str) -> float:
    """The target for one field, by longest matching prefix."""
    hits = [k for k in RESIDUAL_TARGETS if field.startswith(k)]
    return RESIDUAL_TARGETS[max(hits, key=len)] if hits else RESIDUAL_DEFAULT


#: GAMG's coarsest level. Unset it defaults to 10, which on the plate's 12,865,748 cell fluid
#: region is about twenty levels whose coarsest grids hold fewer cells than there are ranks.
#: MEASURED there: 1000 cycles for a factor of 17.8, an asymptotic rate of 0.997 per cycle against
#: the 0.1 to 0.3 a healthy multigrid gives. The same settings reach 3.37e-10 in 0 to 11 cycles on
#: the window case, so it is the parallel coarse grid and not the 13:1 cell.
GAMG_COARSEST_CELLS = 20_000

#: A CAP, not a tolerance. A steady SIMPLE run converges the pressure-velocity coupling in its OUTER
#: loop, so the inner pressure solve has to make progress rather than converge. Unbounded, one hard
#: iteration burns the default 1000 cycles chasing a relTol it will not reach - measured at forty
#: minutes for a single iteration on the plate.
GAMG_MAX_CYCLES = 200


def fv_solution(region: str) -> str:
    if region == FLUID:
        body = ("solvers\n{\n"
                "    p_rgh\n    {\n        solver          GAMG;\n"
                "        tolerance       1e-9;\n        relTol          0.01;\n"
                # DICGaussSeidel rather than GaussSeidel: in parallel OpenFOAM's GaussSeidel is
                # block-Jacobi across processor boundaries, which is where the smoothing is lost
                # on a coarse grid spread over 16 ranks.
                "        smoother        DICGaussSeidel;\n"
                f"        nCellsInCoarsestLevel {GAMG_COARSEST_CELLS};\n"
                # Built once and reused across solves rather than rebuilt per solve.
                "        cacheAgglomeration true;\n"
                # faceAreaPair pairs cells across their LARGEST face, and on this cell the x-normal
                # faces are 10,778 um2 against 779 and 829, so it coarsens along x - which is the
                # strongly coupled direction (A/d is about 170x larger there) and therefore the
                # right direction to coarsen. Named rather than defaulted so that stays on record.
                "        agglomerator    faceAreaPair;\n"
                "        mergeLevels     1;\n"
                "        nPreSweeps      1;\n        nPostSweeps     2;\n"
                f"        maxIter         {GAMG_MAX_CYCLES};\n    }}\n\n"
                '    "(U|h|e)"\n    {\n        solver          PBiCGStab;\n'
                "        preconditioner  DILU;\n        tolerance       1e-10;\n"
                "        relTol          0.01;\n    }\n}\n\n"
                "SIMPLE\n{\n    momentumPredictor yes;\n"
                "    nNonOrthogonalCorrectors 0;\n"
                # No residualControl: this solver does not read one (see RESIDUAL_TARGETS).
                "}\n\n"
                "relaxationFactors\n{\n    fields    { p_rgh 0.7; }\n"
                # NO ENERGY RELAXATION, AND A FACTOR OF 1 IS NOT ABSENCE. This line carried an `h`
                # entry at 0.7, and that entry is the November conjugate imbalance, sitting inside
                # the instrument that exists to find it. `fvMatrix::relax()` forces diagonal
                # dominance with `D[celli] = max(mag(D[celli]), sumOff[celli])` BEFORE `D /= alpha`
                # and then adds `(D - D0)*psi` to the source, so every cell whose off-diagonal sum
                # exceeds its diagonal is fed a spurious watt whatever number sits beside the key.
                # That is a function of SKEWNESS, not of cell count: a perfect-hex control closes
                # at any size, and the delivered plate carries 323,240 skewed faces with 323,159 of
                # them on `fluid_to_solid`. Measured single variable on one 121,500-cell mesh:
                # with the key, -21.45% energy imbalance; without it, +0.002%.
                #
                # THE LOOKUP IS THE GATE, which is why only absence is safe. `relax()` calls
                # `relax(coeff)` only `if (psi_.mesh().relaxEquation(name, relaxCoeff))`, and the
                # name is `psi_.select(isFinalIteration())` - so `hFinal` has to be absent too, and
                # a `".*"` or `default` entry matches `h` as surely as writing it does.
                #
                # WHAT THE OLD COMMENT HERE HAD RIGHT, and it is still true: these channels are
                # hundreds of cells long, so the energy field has to be carried the length of the
                # part, and a run stopped before the coolant has warmed up at all reads as a failed
                # energy balance and is nothing of the kind. Under-relaxation was the wrong remedy
                # for it. With `rhoConst`, `const` transport and a steady solver the enthalpy
                # equation is LINEAR at fixed phi, so relaxing it buys no stability and only
                # injects the term above. Run more outer iterations instead.
                #
                # `U 0.5` STAYS. The momentum equation is genuinely non-linear, nothing here
                # measured it, and the validated three-region template - 14 of 14 on the frozen
                # acceptance gate, energy closing to -0.00014% at a slope of -1.1e-09 percentage
                # points per iteration - carries exactly `U 0.5` on the coolant and an empty block
                # on every solid. The shipped engine writes the same empty block
                # (`engines/cfmesh_conjugate/solver_case.py`), and
                # `tests/unit/engines/test_no_shipped_case_relaxes_the_energy_equation.py` now
                # holds this file to it too.
                "    equations { U 0.5; }\n}\n")
    elif region == SOLID:
        # THE PLATE SOLID'S ENERGY EQUATION, and why it is multigrid too.
        #
        # THIS BRANCH IS THE PLATE SOLID ALONE. It used to be `else:`, and this module writes
        # `(f"system/{r}/fvSolution", fv_solution(r))` for EVERY solid region, so the block below
        # also landed in `system/chip/fvSolution` - where every number in it is wrong (the chip is
        # 3,180,800 cells, 100% hexahedra, max non-orthogonality 0 and ZERO polyhedra, per
        # MESH_REGISTER.md) and where it quietly cost the experiment its single variable.
        #
        # THE DISCRIMINATOR IS IN THE CITED LOG. Two solid h solves go out per outer iteration, one
        # at 348 iterations and one at 13. Multigrid is for the 348. A 13-iteration Krylov solve
        # has nothing to gain from a V-cycle hierarchy and a regression to lose, so the chip keeps
        # the block it already had and the arm changes ONE region.
        #
        # THE TWO CITED FACTS, FIRST. Both are read off the delivered case on the mesh box, under
        # /mnt/work, which is NOT in this repo and not reachable from it. Quoted verbatim so the
        # claim can be checked against the files.
        #
        # /mnt/work/run/log.solve-20, on the mesh box:
        #
        #     DILUPBiCGStab:  Solving for h, Initial residual = 0.040449442, Final residual = 0.00018052671, No Iterations 2
        #     DICPCG:  Solving for h, Initial residual = 0.045763581, Final residual = 0.00042169041, No Iterations 13
        #     DICPCG:  Solving for h, Initial residual = 0.045795543, Final residual = 0.00045780523, No Iterations 348
        #
        # /mnt/work/run/system/solid/fvSolution, on the same box:
        #
        #     "(h|e)" { solver PCG; preconditioner DIC; tolerance 1e-10; relTol 0.01; }
        #
        # So THREE h solves go out per outer iteration - the fluid's DILUPBiCGStab at 2, then the
        # two solid regions at 13 and 348 - and the 348 buys only the factor of 100 that relTol
        # 0.01 asks for. relTol is ALREADY 0.01 in that file, so "loosen the inner tolerance" is
        # NOT an available lever here: it is the lever that is already pulled. I nearly proposed it
        # before reading that file.
        #
        # REPORTED, NOT MEASURED IN THIS REPO. These came off the box with the pressure block above
        # already fixed, and none of them is in any file here, so they are a report and labelled as
        # one: a 20-outer-iteration run from residual 1 to 0.001725, p_rgh cycles 77 down to 34,
        # 0 EPERM and 0 FOAM FATAL, chip peak 311.13 K, solid energy balance +577.34648 against
        # -577.13698 which is 0.036%, about 144 s of wall clock per outer iteration, and a one-time
        # 6,617 s interface map. At 250 outer iterations 144 s is 10.0 h, which is the part this
        # block is trying to address.
        #
        # WHAT THE SOLID T MATRIX IS, WHICH IS WHY NO CONDITION NUMBER IS QUOTED. `solid_T` above
        # writes `compressible::turbulentTemperatureRadCoupledMixed` on every interface patch,
        # which is a MIXED condition, and every other solid T boundary this file writes is Neumann:
        # `externalWallHeatFluxTemperature` in `mode power` on the heated face, and `zeroGradient`
        # on everything else. There is no `fixedValue` anywhere in `solid_T`, and `chip` goes
        # through the same function. So the temperature LEVEL is pinned only by the Robin part of
        # the interface condition, the system is nearly singular, and its smallest eigenvalue is
        # set by that interface coefficient rather than by a Dirichlet mode pi^2*a_y/Ny^2. An
        # earlier version of this comment priced kappa off that mode and read the 348 back out of
        # it. That is deleted rather than patched, because nothing here measures the interface
        # coefficient and a number I cannot source is not an explanation.
        #
        # WHAT DOES HOLD, AND IS THE CASE FOR GAMG: THE ANISOTROPY AND THE COARSENING DIRECTION.
        # The delivered cell is 7.7390 x 107.1357 x 100.6036 um
        # (docs/semiconductor/COMMENSURABILITY.md), so the face conductances A/d are x 1392.7170
        # um, y 7.2672 um, z 8.2415 um: x is 191.6x y and 169.0x z. faceAreaPair pairs cells across
        # their LARGEST face - the x-normal face at 10,778 um2 against 779 and 829 - so it coarsens
        # along x, which is the strongly coupled direction and therefore the right one to coarsen
        # for a 191.6:1 operator. It is the same agglomerator and the same smoother that took p_rgh
        # off its 1000-cycle cap on the fluid region of this same mesh and the same 16 ranks.
        #
        # The solid's non-orthogonality is not the lever either (29.27 max, 2.73 avg,
        # docs/semiconductor/MESH_REGISTER.md): with `corrected` snGrad and
        # nNonOrthogonalCorrectors 0 the correction is EXPLICIT, so it sits in the source term and
        # the matrix the solver sees is the orthogonal A/d part.
        #
        # THE EXPERIMENT, AND THE ONE THING IT MEASURES.
        #
        #     *** THE MEASUREMENT IS WALL CLOCK PER OUTER ITERATION, NOT ITERATION COUNT. ***
        #
        # A GAMG `No Iterations` is a V-CYCLE and costs far more than a PCG iteration, so 348 going
        # to 30 would prove NOTHING on its own. Baseline: the 497 mesh at about 144 s per outer
        # iteration. Arm: the SAME 497 mesh, the same rank count, the same number of outer
        # iterations, changing ONLY the `solid` region's `(h|e)` block - the chip's stays
        # DIC-PCG, which is what makes this one variable and not two. Read the seconds off the solver's own
        # ExecutionTime lines - `read_log` below does not parse them, so that is a by-hand read.
        #
        # REFUTED if seconds per outer iteration does not fall. REFUTED ALSO if GAMG sits at its
        # maxIter cap: a cap that fires is a timeout and not a measurement, and reading a result
        # out of one is how the p_rgh pathology above went unnoticed for a run.
        #
        # NOBODY HAS RUN GAMG ON A SOLID ENERGY EQUATION ON THIS MESH. Order of magnitude only, and
        # the 4x in it is an estimate rather than a measurement: if a GAMG cycle on 43,011,962
        # cells costs about 4x a DIC-PCG iteration then it only wins below about 87 cycles. The
        # early warning that it is NOT working is the per-cycle rate (Final/Initial)^(1/N) on the h
        # line: a healthy V-cycle is 0.1 to 0.3 and the capped p_rgh pathology above was 0.997, so
        # anything worse than 0.5 on the first outer iteration means the agglomeration is not
        # working on the solid's 231,602 polyhedra (docs/semiconductor/MESH_REGISTER.md) - stop the
        # run rather than let it finish.
        #
        # No maxIter here, deliberately. PCG ran under OpenFOAM's default 1000 and the cited log
        # shows it finishing at 348, so leaving the cap at the default keeps the stopping behaviour
        # IDENTICAL and makes the comparison single-variable; a capped arm is then visible as
        # No Iterations 1000 with Final/Initial still above relTol, which is a non-measurement and
        # not a win.
        body = ("solvers\n{\n"
                '    "(h|e)"\n    {\n        solver          GAMG;\n'
                "        tolerance       1e-10;\n        relTol          0.01;\n"
                # DICGaussSeidel for the same parallel reason as p_rgh: OpenFOAM's GaussSeidel is
                # block-Jacobi across processor boundaries, which is where a coarse grid spread
                # over 16 ranks loses its smoothing.
                "        smoother        DICGaussSeidel;\n"
                # The solid is 43,011,962 cells, 3.3x the fluid, so the default 10 would be WORSE
                # here than the pathology it caused there. Same measured-good value, one constant.
                f"        nCellsInCoarsestLevel {GAMG_COARSEST_CELLS};\n"
                # The solid mesh never changes and this equation is solved once per outer iteration
                # for 250+ iterations, so the hierarchy is built once and reused.
                "        cacheAgglomeration true;\n"
                "        agglomerator    faceAreaPair;\n"
                "        mergeLevels     1;\n"
                "        nPreSweeps      1;\n        nPostSweeps     2;\n"
                "    }\n}\n\n"
                "SIMPLE\n{\n    nNonOrthogonalCorrectors 0;\n}\n\n"
                # EMPTY, not the `h 1.0` this carried. A factor of 1 looks like a decision not to
                # relax and is not one: the call is made on a MATCH, and it forces diagonal
                # dominance before it divides. The measurement and the mechanism are in the fluid
                # branch above; the solid is where the fix-up bites hardest, because its 231,602
                # polyhedra are exactly the cells whose off-diagonal sum can exceed their diagonal.
                "relaxationFactors { equations { } }\n")
    else:
        # EVERY OTHER SOLID REGION, which on the plate case is `chip`, KEEPS DIC-PCG. Unchanged
        # from before the solid block above became multigrid, deliberately: the cited log has this
        # solve finishing in 13 iterations, so there is nothing here for a V-cycle to win and a
        # second changed region would cost the experiment above its single variable.
        body = ("solvers\n{\n"
                '    "(h|e)"\n    {\n        solver          PCG;\n'
                "        preconditioner  DIC;\n        tolerance       1e-10;\n"
                "        relTol          0.01;\n    }\n}\n\n"
                "SIMPLE\n{\n    nNonOrthogonalCorrectors 0;\n}\n\n"
                # Empty here for the same reason, and this branch is why the reason is written out
                # three times: the case writer calls `fv_solution` for EVERY solid region, so a key
                # left behind in one branch reaches a region nobody was thinking about.
                "relaxationFactors { equations { } }\n")
    return _head("dictionary", "fvSolution", f"system/{region}") + body


#: Function-object names, used both to write the dictionary and to find the .dat files afterwards.
FN_INLET = "inletFlow"
FN_OUTLET = "outletFlow"
FN_HEAT_FLUID = "heatFluid"
FN_HEAT_SOLID = "heatSolid"
#: The area of the heated face, read off the mesh. `wallHeatFlux` reports WALL patches only, and
#: the engine leaves the outer boundary as `domain_box` of type `patch`, so the die's heated face
#: is never in that table. A DIAGNOSTIC, not a factor in Q_in: the condition imposes watts, so Q_in
#: is the number that was asked for and this says what flux the mesh spread it over (Q / this).
FN_HEATED_AREA = "heatedArea"


def heat_function(region: str) -> str:
    """The `wallHeatFlux` object name for a region.

    The two established names are returned unchanged for `fluid` and `solid`, because the .dat
    files of every run recorded so far are under those directories and `--reuse` reads them.
    """
    if region == FLUID:
        return FN_HEAT_FLUID
    if region == SOLID:
        return FN_HEAT_SOLID
    return "heat" + region[:1].upper() + region[1:]


def _surface_value(name: str, region: str, patch: str, operation: str,
                   fields: str, weight: str | None = None) -> str:
    w = f"        weightField     {weight};\n" if weight else ""
    return (f"    {name}\n    {{\n"
            "        type            surfaceFieldValue;\n"
            '        libs            ("libfieldFunctionObjects.so");\n'
            f"        region          {region};\n"
            "        writeControl    timeStep;\n        writeInterval   1;\n"
            "        log             false;\n        writeFields     false;\n"
            "        writeArea       true;\n"
            "        regionType      patch;\n"
            f"        name            {patch};\n"
            f"        operation       {operation};\n{w}"
            f"        fields          ({fields});\n"
            "    }\n")


def _wall_heat_flux(name: str, region: str, patches: tuple[str, ...]) -> str:
    """Watts through named patches, written ONCE at the end of the run.

    `writeControl onEnd`, not `timeStep`, because this function object writes a volume field
    beside its table and `writeFields false` does not stop it in 2412. On `timeStep` that is one
    time directory per iteration: a 131-iteration run left 131 of them holding nothing but this
    field, which is wasted disk and, when the container runs as root, 262 files the person who
    started the run cannot delete. Only the last row is ever read.
    """
    return (f"    {name}\n    {{\n"
            "        type            wallHeatFlux;\n"
            '        libs            ("libfieldFunctionObjects.so");\n'
            f"        region          {region};\n"
            "        writeControl    onEnd;\n"
            "        log             true;\n        writeFields     false;\n"
            f"        patches         ({' '.join(patches)});\n    }}\n")


#: Two things were tried before the run was simply stopped and restarted, and both are worth not
#: trying again.
#:
#: `residualControl` in the SIMPLE dict does nothing: this solver has no `simpleControl` in it, so
#: the block is read by nobody and refused by nobody.
#:
#: `runTimeControl` with an `equationInitialResidual` condition and `satisfiedAction end` DOES get
#: run, and ended the solve at iteration 3 with every residual still above 0.2. Whatever satisfies
#: that condition, it is not what the field name suggests, and a stop that fires immediately is
#: worse than no stop at all: the run comes back looking like a mesh that cannot be solved.
#:
#: So the run is chunked instead - see `solve_commands` - which uses nothing but `startFrom
#: latestTime` and is checked against the same residuals the verdict uses.
_WHAT_DOES_NOT_WORK = ("residualControl", "runTimeControl")


def _heat_objects(spec: SolveSpec, interfaces: dict) -> list[str]:
    """One `wallHeatFlux` per region, over that region's own interfaces and heated face.

    `interfaces` maps region name to that region's patch list, as read from the mesh. Without it
    the two-region shape is written, unchanged, so a caller that has not been updated gets exactly
    what it got before.
    """
    if not interfaces:
        return [_wall_heat_flux(FN_HEAT_FLUID, FLUID, (FLUID_TO_SOLID,)),
                _wall_heat_flux(FN_HEAT_SOLID, SOLID, (SOLID_TO_FLUID, spec.heated_face))]
    out = []
    for region in sorted(interfaces):
        patches = [p for p in interfaces[region] if is_interface(p, region)]
        if region == spec.heated_region and spec.heated_face not in patches:
            patches.append(spec.heated_face)
        if not patches:
            # A region with no interface and no heat is not part of the thermal path at all. Say
            # nothing about it rather than writing an object over an empty patch list, which
            # `wallHeatFlux` accepts and then reports a zero that looks like a measurement.
            continue
        out.append(_wall_heat_flux(heat_function(region), region, tuple(patches)))
    return out


def control_dict(spec: SolveSpec, *, start: int = 0, end: int | None = None,
                 write_every: int = 0) -> str:
    fns = [
        # Mass in and mass out, and both patch areas. The areas are the point as much as the
        # flows: a staircased port has a smaller area than the CAD's and that shows up here.
        _surface_value(FN_INLET, FLUID, spec.inlet, "sum", "phi"),
        _surface_value(FN_OUTLET, FLUID, spec.outlet, "sum", "phi"),
        # The NUMERATOR of the bulk temperature, sum(phi*T). Divided by sum(phi) above, which is
        # the mass flow, that is exactly the flux-weighted mean: the bulk temperature.
        #
        # `weightedSum` and not `weightedAreaAverage`. A channel's area-average temperature is not
        # its bulk temperature - the slow fluid at the wall is the hot fluid - so the weight has to
        # be the mass flux. But `weightedAreaAverage` multiplies the weight by the face area as
        # well, and phi is ALREADY a flux with the area in it, so weighting by phi there weights by
        # area twice. On a channel whose outlet faces are all the same size that is the same answer;
        # on anything with a mix of face sizes it is a biased one, and the bias lands in the energy
        # balance looking like a mesh defect.
        _surface_value("inletBulkT", FLUID, spec.inlet, "weightedSum", "T", weight="phi"),
        _surface_value("outletBulkT", FLUID, spec.outlet, "weightedSum", "T", weight="phi"),
        *_heat_objects(spec, spec.patch_map),
        # The heated face's AREA. Needed because the heated face is not necessarily a wall, and
        # `wallHeatFlux` will not report one that is not. See FN_HEATED_AREA.
        _surface_value(FN_HEATED_AREA, spec.heated_region, spec.heated_face, "areaAverage", "T"),
    ]
    # `startFrom latestTime` on every chunk after the first, which is what lets the run be stopped,
    # looked at, and picked up again where it left off. `purgeWrite 2` so a long run does not keep
    # a full field set per chunk: two is enough to restart from and to look at.
    last = end if end is not None else spec.iterations
    begin = ("startFrom       startTime;\nstartTime       0;\n" if start <= 0
             else "startFrom       latestTime;\n")
    # THE WRITE INTERVAL IS THE CHUNK LENGTH UNLESS ASKED OTHERWISE, and on a ONE-chunk run
    # that means nothing reaches disk until the final iteration. Right for a short run and
    # wrong for a long one, because of the cost recorded in `chunks` above: a solver start on
    # this case builds the coolant-to-metal map lazily, at the first evaluation of the coupled
    # thermal boundary condition, which is the fluid's energy equation. What is actually MEASURED is
    # the first `ExecutionTime`: process start through the end of iteration 1, 6351.8 s on the
    # 500-division plate and 6616.17 s on the 497. The map dominates that but is not all of it, and
    # the two should not be quoted as one number. A long run therefore wants ONE chunk,
    # to pay that once - and one chunk with no intermediate write is an entire run lost to
    # anything that interrupts it, which on this project has been a laptop suspending, a
    # token expiring and a per-stage timeout firing at 7200 s with the map having taken 6352.
    #
    # `runTimeModifiable` FOLLOWS IT, so a run that is writing periodically can also be
    # stopped cleanly by editing `stopAt` in the dict it is already re-reading. It stays false
    # otherwise rather than becoming true everywhere, which would change every short run too.
    interval = write_every if write_every > 0 else max(1, last - max(start, 0))
    return (_head("dictionary", "controlDict", "system")
            + "application     chtMultiRegionSimpleFoam;\n"
            + begin
            + f"stopAt          endTime;\nendTime         {last};\n"
            "deltaT          1;\nwriteControl    timeStep;\n"
            f"writeInterval   {interval};\npurgeWrite      2;\n"
            "writeFormat     binary;\nwritePrecision  8;\nwriteCompression off;\n"
            "timeFormat      general;\ntimePrecision   6;\n"
            f"runTimeModifiable {'true' if write_every > 0 else 'false'};\n\n"
            "functions\n{\n" + "\n".join(fns) + "}\n")


def decompose_dict(cores: int) -> str:
    """How the mesh is cut up for MPI.

    `scotch`, which partitions by the mesh's own connectivity and needs no geometric hint. A
    hierarchical split would want to be told how many pieces along each axis, and these parts are
    long thin plates where a wrong guess puts a processor boundary down the length of every
    channel.
    """
    return (_head("dictionary", "decomposeParDict", "system")
            + f"numberOfSubdomains {max(1, int(cores))};\nmethod          scotch;\n")


#: The shared-memory component's name. Open MPI 4.x calls it vader; 5.x renamed it sm, and the
#: parameter below renames with it. Pinned to the Open MPI in the image we solve in, which is 4.1.2.
MPI_SHM_BTL = "vader"

#: OpenMPI refuses to start as root without being told to. The container runs as root because the
#: mesh is written into a mounted tree, so this is not a choice either.
#:
#: AND it is told not to use CMA, which is the one flag here that was paid for. MEASURED on a
#: 59,058,510 cell plate, Open MPI 4.1.2 in the mesh image, 16 ranks:
#:
#:   68,548 x "Read -1, expected <N>, errno = 1", stuck on iteration 1 after 87 minutes with all
#:   16 cores pinned. errno 1 is EPERM. Messages ran from 4,253 B to 354,728,250 B.
#:
#: `ompi_info` in that image reports btl_vader_single_copy_mechanism = cma, so vader moves large
#: messages with process_vm_readv, and Docker's default seccomp profile gates that syscall behind
#: CAP_SYS_PTRACE. The container reports Seccomp: 2 and no cap_sys_ptrace in CapEff, so every
#: single-copy transfer is refused. `none` falls back to the shared-memory FIFO, which needs no
#: capability.
#:
#: THE SMALL CASE DID NOT SHOW IT. The same image and the same flags ran the window case to 1500
#: iterations with p_rgh at 3.37e-10, heat closed to 0.00% and mass closed, logging 40 of those
#: lines instead of 68,548: its messages fit in the FIFO and never reached CMA. A reference case
#: that is smaller than the real one does not exercise this.
#:
#: --cap-add=SYS_PTRACE would keep CMA and save one memcpy per large message, but it has to be
#: granted everywhere a container is launched, it is a privilege the solve does not otherwise need,
#: and it is not available in every runtime. Correctness should not depend on a host privilege;
#: add the capability as an optimisation if the copy ever measures.
MPI_FLAGS = ("--allow-run-as-root",
             "-mca", "btl_base_warn_component_unused", "0",
             "-mca", f"btl_{MPI_SHM_BTL}_single_copy_mechanism", "none")


SOLVER = "chtMultiRegionSimpleFoam"


def decompose_command() -> str:
    """`-allRegions`, because a multi-region case has to be cut up the same way in both regions or
    the interface stops being conformal across processor boundaries. Cutting one region at a time is
    the mistake available here."""
    return "decomposePar -allRegions -force"


def mpi_slots(cpuinfo: str = "") -> int:
    """How many ranks Open MPI will offer, which is PHYSICAL CORES and not hardware threads.

    MEASURED. A 59,058,510 cell case was decomposed into 30 subdomains in 7.9 minutes and the
    solver died in 0.0 minutes, before its first equation:

        There are not enough slots available in the system to satisfy the 30 slots that were
        requested by the application: chtMultiRegionSimpleFoam

    `nproc` on that box says 32. `lscpu` says 2 sockets x 8 cores per socket x 2 threads per core.
    Open MPI 4.1.2 maps a slot to a core by default, so it offered 16. `os.cpu_count()` answers the
    question nobody asked here.

    Counted as Open MPI counts it: distinct (physical id, core id) pairs in /proc/cpuinfo. A kernel
    or an architecture that does not publish those falls back to `os.cpu_count()`, which is wrong on
    a hyperthreaded machine but is the only number available and is better than refusing to run.
    """
    import os

    text = cpuinfo
    if not text:
        try:
            text = Path("/proc/cpuinfo").read_text(errors="replace")
        except OSError:
            text = ""
    pairs = set()
    phys = core = None
    for line in text.splitlines():
        if ":" not in line:
            # a blank line ends one processor's block
            if phys is not None and core is not None:
                pairs.add((phys, core))
            phys = core = None
            continue
        key, _, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if key == "physical id":
            phys = value
        elif key == "core id":
            core = value
    if phys is not None and core is not None:
        pairs.add((phys, core))
    if pairs:
        return len(pairs)
    return max(1, os.cpu_count() or 1)


def refuse_for_mpi_slots(cores: int, slots: int) -> str:
    """Why this many ranks cannot be run here, or "" if they can.

    BEFORE decomposePar, not after. The failure is loud and immediate when the solver starts, so
    nothing is corrupted by it, but the decomposition that precedes it costs 7.9 minutes on a plate
    and has to be redone with the right number anyway.
    """
    if cores <= slots:
        return ""
    return (f"{cores} ranks were asked for and Open MPI will offer {slots}. A slot is a physical "
            f"CORE, not a hardware thread, so a box whose nproc says {slots * 2} still runs only "
            f"{slots} ranks. Pass --cores={slots} or fewer. Asking anyway costs a full "
            "decomposePar and then dies before the first equation.")


def solver_command(cores: int) -> str:
    if cores <= 1:
        return SOLVER
    return f"mpirun {' '.join(MPI_FLAGS)} -np {cores} {SOLVER} -parallel"


def solve_commands(spec: SolveSpec) -> list[tuple[str, str]]:
    """The (stage, shell command) list for one unchunked solve. Kept for a single-shot run."""
    cmds = [("solve", solver_command(spec.cores))]
    if spec.cores > 1:
        cmds.insert(0, ("decomposePar", decompose_command()))
    return cmds


def chunks(total: int, size: int) -> list[tuple[int, int]]:
    """(start, end) iteration ranges for a chunked run.

    A CHUNK COSTS A SOLVER START, AND ON THIS CASE A SOLVER START IS EXPENSIVE. The interface
    between the coolant and the metal is a `mappedWall` of 4,434,103 faces on the 497-division
    plate and 4,446,004 on the 500, and its map is built
    once per solver process, lazily, at the first evaluation of the coupled thermal condition -
    which is the fluid's energy equation, so nothing is printed and the cost is unTIMEd. The figure
    that IS measured is the first `ExecutionTime`, process start through the end of iteration 1:
    6351.8 s on the 500-division plate and 6616.17 s on the 497, about 1.8 h. Reading the mesh is
    not in it to speak of: a live start was sampled from /proc every 60 s and showed zero
    read_bytes with all 16 ranks compute-bound, so treat the whole figure as the price of a solver
    start rather than of the disk.

    AND IT IS PAID TWICE, once per side. Each region builds its own map when ITS coupled condition
    is first evaluated, so `fluid_to_solid` is built at the fluid's energy equation and
    `solid_to_fluid` again at the solid's, both over the same 4,446,004 faces. On the 500-division
    plate the fluid side finished about 2,200 s in while iteration 1 still had not, which is what
    the one-map model could not account for.

    So a small chunk pays all of that over and over. On the plate the chunk wants to be the whole
    run; the saving chunking exists for is iterations after convergence, and those are cheap by
    comparison.

    Chunking is how the run gets stopped when it is finished, given that neither of the solver's
    own mechanisms will do it. Each chunk runs to its end, writes its fields, and the caller reads
    the residuals out of the log and decides whether to ask for another. The cost is one field
    write per chunk and the saving is every iteration after convergence, which on the measured case
    was most of them.
    """
    if total < 1 or size < 1:
        raise SolveError(f"need at least one iteration and one per chunk, got {total} and {size}")
    out = []
    done = 0
    while done < total:
        nxt = min(done + size, total)
        out.append((done, nxt))
        done = nxt
    return out


def write_case(workspace: Path, spec: SolveSpec, fluid_patches: list[str],
               solid_patches, faces: dict[str, int] | None = None) -> list[str]:
    """Write every file the solve needs onto a workspace that already holds the meshes.

    The patch lists come from the MESH, read out of each region's polyMesh/boundary, never from a
    list of what the block was supposed to have. `splitMeshRegions` keeps on each side only the
    faces that side owns, so the fluid region of a part whose coolant never reaches zmax has no
    zmax patch at all - and a field file naming a patch that is not there is a fatal error before
    the first iteration.

    `solid_patches` is either one region's list, which means the two-region case and the region
    `solid`, or a mapping of region name to that region's patches, which is how a three-region
    plate is passed. Both are accepted so that every two-region caller and every two-region run
    recorded before this keeps working unchanged.
    """
    ws = Path(workspace)
    by_region = ({SOLID: list(solid_patches)} if isinstance(solid_patches, (list, tuple, set))
                 else {r: list(p) for r, p in solid_patches.items()})
    # THE MESH DECIDES WHICH REGIONS EXIST, not the spec. A spec naming a region the mesh does not
    # have would write fields into a directory the solver never reads; a mesh region the spec does
    # not name is worse, because `regionProperties` then leaves it out and the solver steps over it
    # in silence. Both are refused here, before anything is written.
    named = [s.name for s in spec.solid_regions]
    if sorted(named) != sorted(by_region):
        raise SolveError(
            f"the mesh has solid regions {sorted(by_region)} and the spec describes "
            f"{sorted(named)}. A region the spec leaves out is left out of regionProperties too, "
            "and then it is not solved and nothing says so.")
    if spec.region_patches:
        # TWO SOURCES OF TRUTH IS THE BUG, not the mismatch. If the spec carries a map and the
        # caller hands a different one, the fields get written from the argument and the heat
        # objects from the spec, so the audit measures patches the fields never configured. Refuse
        # rather than pick one.
        mine = {FLUID: sorted(fluid_patches), **{r: sorted(p) for r, p in by_region.items()}}
        theirs = {r: sorted(p) for r, p in spec.patch_map.items()}
        if mine != theirs:
            raise SolveError(
                "the spec's region_patches and the patch lists passed to write_case disagree: "
                f"passed {mine}, spec has {theirs}. The fields would be written from one and the "
                "heat objects from the other.")
    # ZERO WATTS IN IS A VACUOUS RUN, not a failed one, and it is refused here for the same
    # reason a heated face with no faces on it is: every energy comparison would be against zero
    # and would pass. `heat_power` is deliberately undefaulted (see SolveSpec), so this is also
    # what a caller that has not been moved off `heat_flux` lands on.
    if spec.heat_power <= 0:
        raise SolveError(
            f"the heat into {spec.heated_region}/{spec.heated_face} is {spec.heat_power} W, so "
            "there is nothing to put in and every energy comparison would be vacuous rather than "
            "failed. This run is driven in WATTS, not W/m2: `mode power` makes Q exactly what was "
            "asked for whatever area the mesh gave that face.")
    heated_patches = by_region.get(spec.heated_region, [])
    for role, face, present in (("inlet", spec.inlet, fluid_patches),
                                ("outlet", spec.outlet, fluid_patches),
                                ("heated face", spec.heated_face, heated_patches)):
        if face not in present:
            where = spec.heated_region if role == "heated face" else FLUID
            raise SolveError(
                f"the {role} is {face}, and region {where} has no such patch. It has "
                f"{sorted(present)}. Either the coolant does not reach that face or the part is "
                "built the other way up.")
        # A NAMED PATCH WITH ZERO FACES is the failure worth catching here, and the heated face is
        # the one where it does most damage: a fixed flux on no faces integrates to zero watts, so
        # the reference every energy comparison is taken against is zero, every comparison is
        # skipped, and the run reports a mesh that held up without a single watt having been
        # accounted for. The port gate in engines/cfmesh/conjugate already refuses this for the
        # inlet and the outlet; nothing did for the heated face.
        if faces is not None and faces.get(face, 0) <= 0:
            raise SolveError(
                f"the {role} patch {face} exists but carries no faces, so nothing is there to "
                f"{'flow through' if role != 'heated face' else 'put heat through'}. On the heated "
                "face that means zero watts in, which makes every energy comparison vacuous rather "
                "than failed.")
    # THE INTERFACES HAVE TO MATCH UP, both ways. `fluid_to_solid` on the fluid needs
    # `solid_to_fluid` on the solid or the coupled condition has nothing to read `Tnbr` from, and
    # the error OpenFOAM gives for that names a field, not a patch. Checking it here costs nothing
    # and the alternative is reading a stack trace.
    sides = {FLUID: list(fluid_patches), **by_region}
    for region, patches in sides.items():
        for p in patches:
            if not is_interface(p, region):
                continue
            other = neighbour_of(p, region)
            want = f"{other}{_TO}{region}"
            if other not in sides:
                raise SolveError(
                    f"region {region} has an interface patch {p}, so there should be a region "
                    f"{other}, and the mesh has {sorted(sides)}.")
            if want not in sides[other]:
                raise SolveError(
                    f"{region} has {p} but {other} has no {want}, so that interface is coupled "
                    f"from one side only. {other} has {sorted(sides[other])}.")

    written = []
    files = [
        ("constant/regionProperties", region_properties(tuple(s.name for s in spec.solid_regions))),
        ("constant/g", gravity()),
        ("constant/fluid/thermophysicalProperties", fluid_thermo(spec.coolant)),
        ("constant/fluid/turbulenceProperties", turbulence()),
        ("0/fluid/T", fluid_T(spec, fluid_patches)),
        ("0/fluid/U", fluid_U(spec, fluid_patches)),
        ("0/fluid/p_rgh", fluid_p_rgh(spec, fluid_patches)),
        ("0/fluid/p", fluid_p(spec, fluid_patches)),
        ("system/controlDict", control_dict(spec)),
        ("system/fvSchemes", fv_schemes(FLUID)),
        ("system/fvSolution", fv_solution(FLUID)),
        ("system/fluid/fvSchemes", fv_schemes(FLUID)),
        ("system/fluid/fvSolution", fv_solution(FLUID)),
        ("system/decomposeParDict", decompose_dict(spec.cores)),
        ("system/fluid/decomposeParDict", decompose_dict(spec.cores)),
    ]
    for solid in spec.solid_regions:
        r, ps = solid.name, by_region[solid.name]
        files += [
            (f"constant/{r}/thermophysicalProperties", solid_thermo(solid.metal, r)),
            (f"0/{r}/T", solid_T(spec, ps, r)),
            (f"0/{r}/p", solid_p(spec, ps, r)),
            (f"system/{r}/fvSchemes", fv_schemes(r)),
            (f"system/{r}/fvSolution", fv_solution(r)),
            (f"system/{r}/decomposeParDict", decompose_dict(spec.cores)),
        ]
    for rel, text in files:
        path = ws / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        written.append(rel)
    return written


# #
# reading what happened
# #
def _num(token: str):
    try:
        return float(token)
    except ValueError:
        return token


def read_dat(path: Path) -> tuple[list[str], list[list]]:
    """A function object's .dat file: '#' header lines, then whitespace columns.

    The LAST header line names the columns, which is how a value gets found by name rather than by
    position: the column order changes with the operation and with the version, and the names do
    not. Tokens that are not numbers are kept as text, because `wallHeatFlux` puts the patch name
    in a column and a row-wide float() throws the whole row away.
    """
    header: list[str] = []
    rows: list[list] = []
    for line in path.read_text(errors="replace").splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("#"):
            if (cols := s.lstrip("#").split()):
                header = cols
            continue
        rows.append([_num(t) for t in s.split()])
    return header, rows


#: Where a function object's tables go, and the one directory that has to be cleared between runs.
POST = "postProcessing"


#: Directories a workspace keeps when a solve starts. Everything else that looks like a time is
#: the previous run's state.
_KEEP = frozenset({"0", "constant", "system", "triSurface"})


def _is_time_dir(name: str) -> bool:
    if name in _KEEP:
        return False
    try:
        float(name)
    except ValueError:
        return False
    return True


def clear_previous_run(root: Path) -> tuple[int, int]:
    """Delete the previous solve's readings AND its state. Returns (readings, time directories).

    TWO HALVES OF ONE DEFECT: a workspace remembers the last run, and both halves are silent.
    The readings half was found by review; this half was found by using it.
    `chtMultiRegionSimpleFoam` is restarted once per chunk with `startFrom latestTime`, and
    `latestTime` is whatever time directory is on disk - including the previous run's. Measured on
    the pin-fin part: an earlier 1000-iteration run left processor*/250, 500, 750 and 1000 behind,
    `decomposePar -force` rewrites the mesh and processor*/0 but leaves the rest, so the second
    chunk of the next run asked to go from 500 to 1000, found 1000 already there, and returned in
    two seconds having done nothing. Every chunk after it then continued from a state the previous
    run wrote. Nothing failed and the iteration count in the log looked plausible.

    `purgeWrite` does not help: it prunes within one run's own writes and knows nothing about the
    run before.
    """
    ws = Path(root)
    readings = clear_post(ws)
    times = 0
    roots = [ws] + sorted(d for d in ws.glob("processor*") if d.is_dir())
    for base in roots:
        for d in base.iterdir():
            if d.is_dir() and _is_time_dir(d.name):
                shutil.rmtree(d, ignore_errors=True)
                times += 1
    return readings, times


#: `processor` followed by digits and nothing else. OpenFOAM's collated format writes a
#: `processors<N>` directory beside the singular ones and a reconstruction reads THAT instead, so
#: the plural must not be swept up with the singular.
_PROCESSOR_DIR = re.compile(r"^processor(\d+)$")


def clear_orphan_processors(root: Path, cores: int) -> list[str]:
    """Remove the processor directories a decomposition into `cores` will not overwrite.

    MEASURED. The plate run root held 30 `processor*` directories while 16 ranks ran. An earlier
    attempt decomposed into 30 and had its solver refuse the rank count; the next decomposed into
    16. `decomposePar -force` rewrites processor0 through processor15 and leaves processor16 through
    processor29 holding the earlier decomposition's mesh and fields.

    THE ONE CHECK YOU WOULD RUN SAYS THEY ARE FINE. All thirty directories' mtimes read the earlier
    attempt's time, because decomposePar rewrites their contents and not the directories themselves.

    `reconstructPar` counts the processor directories it finds, so thirty present where sixteen were
    used is either a refusal or a reconstruction across two decompositions, and a mesh or a field
    read back from that is not this run's.

    `clear_previous_run` does NOT cover this. That removes the TIME directories inside each
    processor directory, which is a different defect with a different cause, and a processor
    directory whose time directories are gone is still there and still counted.

    Called before a decomposition into `cores` subdomains, which then rewrites 0 .. cores-1. A
    serial run therefore keeps processor0, which a serial solve never reads because it reads the
    mesh in `constant/`. Returns the names removed, in numeric order.
    """
    ws = Path(root)
    if not ws.is_dir():
        return []
    keep = max(1, int(cores))
    gone = []
    for d in ws.iterdir():
        if not d.is_dir():
            continue
        m = _PROCESSOR_DIR.match(d.name)
        if m is None or int(m.group(1)) < keep:
            continue
        gone.append((int(m.group(1)), d))
    gone.sort()
    for _n, d in gone:
        shutil.rmtree(d, ignore_errors=True)
    return [d.name for _n, d in gone]


def clear_post(root: Path) -> int:
    """Delete the whole postProcessing tree. Call before a solve, never before reading one.

    THE READINGS DO NOT KNOW WHICH RUN THEY CAME FROM. A solve writes
    `postProcessing/<region>/<fn>/<startTime>/<fn>.dat`, and a chunked run writes one startTime
    directory per chunk, so the only way to pick the final row is to take the greatest Time across
    all of them. Run the same workspace again at a different operating point and stop sooner than
    last time, and the greatest Time in the tree belongs to the PREVIOUS run: a 0.25 m/s re-solve
    capped at 250 iterations reads back the 1 m/s run's 6.5 W and 20.18 K rise, prints them under
    the new velocity, and still reports that mass balances and the heat closes, because both halves
    of every comparison are stale together. There is no self-consistency check that catches that -
    the stale numbers are perfectly consistent with each other.

    So the tree is cleared when a solve starts. Returns how many files went, for the record.
    """
    base = Path(root) / POST
    if not base.is_dir():
        return 0
    n = sum(1 for _ in base.rglob("*") if _.is_file())
    shutil.rmtree(base, ignore_errors=True)
    return n


def dat_files(root: Path, function: str) -> list[Path]:
    """Every .dat this function object wrote, wherever OpenFOAM put it.

    Searched rather than constructed, because the path is
    `postProcessing/<region>/<function>/<startTime>/<file>.dat` in a multi-region case and
    `postProcessing/<function>/<startTime>/<file>.dat` in a single-region one. Hard-coding either
    shape gives a run that reports every reading as missing and looks like a failed solve.
    """
    base = Path(root) / POST
    if not base.is_dir():
        return []
    return sorted(d for d in base.rglob("*.dat") if function in d.parts)


#: Never the answer to "which column holds the value", whatever is being looked for. `Time` is the
#: first column of every one of these files, and a substring search for a field called T finds it
#: there before it finds `weightedAreaAverage(T)`. That read the iteration number as a temperature,
#: so the inlet and the outlet both came back as 1500 K, their difference was exactly zero, and the
#: coolant was reported as carrying no heat at all on a mesh that was carrying 6.5 W correctly.
#: Caught by the energy balance, which is the point of taking four readings of the same watts.
_NEVER_A_VALUE = ("Time",)


def dat_value(root: Path, function: str, column_contains: str,
              *, where: tuple[str, str] | None = None) -> float | None:
    """The last value in the column whose name contains `column_contains`.

    An exact name wins over a substring, and the time column is never a candidate. `where` filters
    rows on a text column first, which is what `wallHeatFlux` needs: it writes one row per patch
    per time, so the last row of the file is whichever patch happened to be listed last and not
    the patch asked for.
    """
    # THE LATEST ROW ACROSS EVERY FILE, by its Time column. A chunked run restarts the solver, and
    # each restart writes a fresh `<name>_<startTime>.dat` beside the one before it, so "the last
    # row of the first file that matches" is whichever chunk sorted first alphabetically. On a
    # three-chunk run that is the first 500 iterations, reported as the final answer.
    best_time = float("-inf")
    best: float | None = None
    for dat in dat_files(root, function):
        header, rows = read_dat(dat)
        candidates = [i for i, c in enumerate(header) if c not in _NEVER_A_VALUE]
        want = next((i for i in candidates if header[i] == column_contains), None)
        if want is None:
            want = next((i for i in candidates if column_contains in header[i]), None)
        if want is None:
            continue
        key = next((i for i, c in enumerate(header) if where and c == where[0]), None)
        when = next((i for i, c in enumerate(header) if c == "Time"), None)
        for row in rows:
            if where is not None and (key is None or key >= len(row) or row[key] != where[1]):
                continue
            if want >= len(row) or not isinstance(row[want], float):
                continue
            t = row[when] if when is not None and when < len(row) else 0.0
            if not isinstance(t, float):
                t = 0.0
            if t >= best_time:
                best_time, best = t, row[want]
    return best


def heat_through(root: Path, function: str, patch: str) -> float | None:
    """Watts through one patch, from `wallHeatFlux`'s integral column."""
    return dat_value(root, function, "integral", where=("patch", patch))


#: `nan` and `-nan` ARE IN THE CHARACTER CLASS on purpose. A diverged OpenFOAM run prints
#: "Initial residual = -nan", and a pattern that only matches digits does not fail on that line, it
#: SKIPS it. The field then has no residual at all, so it is absent from `residuals`, so `unmet`
#: never looks at it, so the worst possible run - every equation blown up - comes back converged
#: with a clean verdict. Matching it and letting float() produce a nan is what makes it visible,
#: and `unmet` treats a non-finite residual as unmet because `nan > target` is False.
_RESIDUAL = re.compile(
    r"Solving for (?P<field>\w+), Initial residual = (?P<value>-?(?:nan|inf|[0-9.eE+-]+))",
    re.I)
_REGION_MARK = re.compile(r"Solving for (?:fluid|solid) region (?P<region>\w+)")
_MINMAX_T = re.compile(r"Min/max T:\s*([-0-9.eE+]+)\s+([-0-9.eE+]+)")
_TIME = re.compile(r"^Time = ([0-9.eE+-]+)", re.M)
#: The line the solver prints when an outer iteration has FINISHED. It is the only marker that
#: says so: a `Time = N` header is printed on the way in.
_FINISHED = re.compile(r"^ExecutionTime = .*$", re.M)


@dataclass
class SolveReport:
    iterations_run: int = 0
    #: True when every equation's last initial residual is at or below its target. Computed here
    #: because the solver will not do it (see RESIDUAL_TARGETS), and it is the difference between
    #: a converged answer and a half-finished one: an unfinished run has a coolant that has not
    #: warmed up yet, which reads as a broken energy balance and is nothing of the kind.
    converged: bool = False
    #: field -> (first initial residual, last initial residual), keyed region:field.
    residuals: dict[str, tuple[float, float]] = field(default_factory=dict)
    #: The FINAL state, which is what the gates judge.
    t_min: float | None = None
    t_max: float | None = None
    #: The coldest and hottest the field was at any iteration. A transient excursion, reported
    #: because a large one says the relaxation is too aggressive, and NOT gated on, because it is
    #: not the answer.
    t_ever_min: float | None = None
    t_ever_max: float | None = None
    mass_in: float | None = None
    mass_out: float | None = None
    inlet_area: float | None = None
    outlet_area: float | None = None
    interface_area: float | None = None
    bulk_t_in: float | None = None
    bulk_t_out: float | None = None
    q_in: float | None = None
    q_solid: float | None = None
    q_fluid: float | None = None
    q_coolant: float | None = None
    #: The SECOND interface, when there is one: the same watts crossing from the die into the
    #: plate, read from each side. None on a two-region part, which has no such interface.
    q_chip_side: float | None = None
    q_plate_side: float | None = None
    #: The heated face's area, which the imposed power is spread over, and whether Q_in came from
    #: the condition rather than the solver.
    heated_area: float | None = None
    q_in_from_condition: bool = False
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def unmet(self) -> list[tuple[str, float, float]]:
        """(field, residual reached, target) for every equation still above its target.

        A NON-FINITE residual counts as unmet, and the explicit test is the point: `nan > target`
        is False, so an equation that blew up would otherwise be read as having met its target.
        """
        out = []
        for key, (_first, last) in sorted(self.residuals.items()):
            target = residual_target(key.split(":")[-1])
            if not math.isfinite(last) or last > target:
                out.append((key, last, target))
        return out

    @property
    def mass_closes(self) -> bool:
        if self.mass_in is None or self.mass_out is None:
            return False
        scale = max(abs(self.mass_in), abs(self.mass_out))
        return scale > 0 and abs(self.mass_in + self.mass_out) / scale < 1e-3

    def heat_gap(self, a: float | None, b: float | None) -> float | None:
        """The relative gap between two readings of the same watts, or None if it cannot be taken.

        A NON-FINITE reading returns infinity rather than None, so a diverged solve is a gap past
        every tolerance rather than a missing comparison. `nan > tol` is False, so a nan reading
        would otherwise be reported as heat agreeing to nan per cent and pass.
        """
        if a is None or b is None or a == 0:
            return None
        if not (math.isfinite(a) and math.isfinite(b)):
            return math.inf
        return abs(abs(b) - abs(a)) / abs(a)

    @property
    def ok(self) -> bool:
        return not self.problems


def read_log(text: str) -> tuple[int, dict[str, tuple[float, float]],
                                 float | None, float | None, float | None, float | None]:
    """Iterations reached, residuals per region:field, and FOUR temperatures.

    (iterations, residuals, final_min, final_max, ever_min, ever_max).

    THE FINAL STATE AND THE WHOLE HISTORY ARE DIFFERENT NUMBERS, and conflating them cost a
    correct mesh its verdict. Taking the minimum over every `Min/max T` line in the log gives the
    coldest the field was at ANY iteration, which on a steady SIMPLE run is somewhere in the
    transient and not the answer. The pin-fin part converged with its fluid at exactly 300.0 K and
    its metal at 327.1 K, both perfectly bounded, and was reported as reaching 290.2 K and refused
    for non-physical overshoot. Three parts were being misreported that way.

    So the gate uses the final values and the excursion is reported as what it is: a note about the
    relaxation, not a defect in the mesh.

    The region marker matters twice over: both regions solve a field called `h`, and both print
    their own `Min/max T`, so a parse that does not keep them apart reports one region's final
    temperature as the other's.
    """
    # TWO NUMBERS OUT OF TWO DIFFERENT WINDOWS, which is the point of this block.
    #
    # THE COUNT is where the run GOT TO, from the whole log. `Time = N` is printed on the way INTO
    # an iteration, so a run killed inside iteration 10 reached 10, and "stopped at iteration 10 of
    # 200" is what a reader wants to be told.
    #
    # THE READINGS are the last COMPLETE iteration's, and that is the fix. run500 was killed after
    # iteration 10 had printed the fluid's momentum and energy solves and its own Min/max T, but
    # before p_rgh, before the solid and chip regions and before any ExecutionTime. The verdict
    # then judged a state that never existed: the fluid from the half-printed 10 beside the solid
    # and chip from 9. Measured on that log, it reported fluid:Uy as 0.055 where the last complete
    # value was 0.0868 and fluid:h as 0.0729 where it was 0.0813, so the fluid looked about 19%
    # better converged than it was. Harmless 3% of the way to converging, which is where that run
    # was. Wrong on a nearly converged one, which is exactly when the verdict is worth having.
    #
    # Conflating the two - counting only finished iterations - was tried first and is wrong twice
    # over. It reports 0 for a log that has started an iteration and finished none, and it breaks
    # every abbreviated fixture in the test suite, which writes complete iterations without an
    # ExecutionTime because nothing used to read one.
    times = _TIME.findall(text)
    iterations = int(float(times[-1])) if times else 0
    if (done := list(_FINISHED.finditer(text))):
        text = text[:done[-1].end()]
    region = "?"
    res: dict[str, list[float]] = {}
    for line in text.splitlines():
        if (m := _REGION_MARK.search(line)):
            region = m.group("region")
            continue
        if (m := _RESIDUAL.search(line)):
            key = f"{region}:{m.group('field')}"
            res.setdefault(key, []).append(float(m.group("value")))
    # Per region, so the LAST line each one printed is that region's final state.
    final: dict[str, tuple[float, float]] = {}
    ever_lo = ever_hi = None
    region = "?"
    for line in text.splitlines():
        if (m := _REGION_MARK.search(line)):
            region = m.group("region")
            continue
        if (m := _MINMAX_T.search(line)):
            lo_v, hi_v = float(m.group(1)), float(m.group(2))
            final[region] = (lo_v, hi_v)
            ever_lo = lo_v if ever_lo is None else min(ever_lo, lo_v)
            ever_hi = hi_v if ever_hi is None else max(ever_hi, hi_v)
    final_lo = min((v[0] for v in final.values()), default=None)
    final_hi = max((v[1] for v in final.values()), default=None)
    return (iterations, {k: (v[0], v[-1]) for k, v in res.items() if v},
            final_lo, final_hi, ever_lo, ever_hi)


def _bulk(weighted_sum: float | None, mass_flow: float | None) -> float | None:
    """sum(phi*T) / sum(phi), which is the bulk temperature, or None if either half is missing."""
    if weighted_sum is None or not mass_flow:
        return None
    value = weighted_sum / mass_flow
    return value if math.isfinite(value) else None


def progress(log_text: str) -> tuple[int, bool]:
    """(iterations reached, whether every equation is at or below target) from a log so far.

    The between-chunks question, answered with exactly the same residuals and the same targets the
    final verdict uses. A cheaper check here than there would be a run that stops on one criterion
    and is judged on another.
    """
    iterations, residuals, _lo, _hi, _elo, _ehi = read_log(log_text)
    probe = SolveReport(residuals=residuals)
    return iterations, bool(residuals) and not probe.unmet


def collect(workspace: Path, spec: SolveSpec, log_text: str, *,
            exit_code: int | None = None, stage_seconds: float | None = None,
            timeout_seconds: int | None = None) -> SolveReport:
    """Everything measurable about the run, and the verdict on the mesh.

    HOW THE RUN ENDED IS AN INPUT, because it cannot be read out of the log. A solver killed by
    its own stage timeout writes a log that ends exactly like one killed by anything else: no
    FOAM FATAL, no message, just a line that stops. `foam` in the driver already converts that
    into rc 124 and already times the stage, so the evidence existed and was simply not handed
    over - and the verdict spent it telling a reader to look for a divergence that never
    happened. All three are optional and default to the old wording, so the platform-side
    caller in semi.py is unaffected.
    """
    ws = Path(workspace)
    r = SolveReport()
    (r.iterations_run, r.residuals, r.t_min, r.t_max,
     r.t_ever_min, r.t_ever_max) = read_log(log_text)
    r.converged = bool(r.residuals) and not r.unmet

    r.mass_in = dat_value(ws, FN_INLET, "sum(phi)")
    r.mass_out = dat_value(ws, FN_OUTLET, "sum(phi)")
    r.inlet_area = dat_value(ws, FN_INLET, "Area")
    r.outlet_area = dat_value(ws, FN_OUTLET, "Area")
    # sum(phi*T) / sum(phi). Both halves carry the same sign, so the quotient is a temperature.
    #
    # BY ITS EXACT COLUMN NAME, because the operation these function objects use has changed once
    # already. A run written when the bulk temperature was a `weightedAreaAverage` has a column of
    # temperatures where this expects a sum of phi*T, and dividing one by the mass flow gives a
    # number near zero that is not a temperature and not flagged as anything. `--reuse` on a run
    # that predates the current case has to say so rather than compute from it.
    r.bulk_t_in = _bulk(dat_value(ws, "inletBulkT", "weightedSum(T)"), r.mass_in)
    r.bulk_t_out = _bulk(dat_value(ws, "outletBulkT", "weightedSum(T)"), r.mass_out)
    if r.bulk_t_in is None and dat_value(ws, "inletBulkT", "weightedAreaAverage(T)") is not None:
        r.problems.append(
            "the bulk temperatures in this workspace were written as weightedAreaAverage and this "
            "reads weightedSum, so these readings predate the current case. They cannot be "
            "re-judged; re-solve the workspace.")

    r.interface_area = dat_value(ws, FN_HEAT_FLUID, "Area")
    r.q_fluid = heat_through(ws, FN_HEAT_FLUID, FLUID_TO_SOLID)
    r.q_solid = heat_through(ws, FN_HEAT_SOLID, SOLID_TO_FLUID)
    # FROM THE HEATED REGION'S OWN OBJECT. `wallHeatFlux` takes one region, so when the heat goes
    # in through the die this patch is not on `heatSolid` at all and the old read came back None -
    # which skips every comparison against Q_in and leaves the verdict with nothing behind it.
    r.q_in = heat_through(ws, heat_function(spec.heated_region), spec.heated_face)
    r.heated_area = dat_value(ws, FN_HEATED_AREA, "Area")
    if r.q_in is None:
        # FROM THE CONDITION. `wallHeatFlux` reports wall patches only and the heated face is of
        # type `patch`, so it is not in that table at all. The condition imposes a POWER, so this
        # is the number that was ASKED FOR, exactly, with no area in it - which is the right thing
        # to compare the four the solver produced against.
        #
        # AND IT NO LONGER NEEDS THE AREA READING. This was `heat_flux * heated_area` under
        # `and r.heated_area`, so a run whose `heatedArea` object had not written left Q_in None,
        # which skips every comparison against it and leaves the verdict with nothing behind it.
        r.q_in = spec.heat_power
        r.q_in_from_condition = True
    extra = [x.name for x in spec.solid_regions if x.name != SOLID]
    if extra:
        other = extra[0]
        r.q_chip_side = heat_through(ws, heat_function(other), f"{other}{_TO}{SOLID}")
        r.q_plate_side = heat_through(ws, FN_HEAT_SOLID, f"{SOLID}{_TO}{other}")

    if r.mass_in is not None and r.bulk_t_in is not None and r.bulk_t_out is not None:
        r.q_coolant = abs(r.mass_in) * spec.coolant.cp * (r.bulk_t_out - r.bulk_t_in)

    if r.iterations_run < spec.iterations and not r.converged:
        stopped = (f"the run stopped at iteration {r.iterations_run} of {spec.iterations} with "
                   "residuals still above target, so it did not stop because it was finished. ")
        if exit_code == 124:
            # THE CAUSE THAT USED TO BE GUESSED AT. On run500 this sentence said "it either diverged
            # or hit an error" and it was neither: the solver was killed by the 7200 s per-stage
            # timeout after spending 6351.8 s of it building the coolant-to-metal interface map, so
            # 88% of the allowance went on start-up and 9 of 200 iterations were bought with the
            # rest. The reader goes looking for a divergence, and the number that explains it is
            # sitting in the caller.
            took = f"{stage_seconds:.0f} s" if stage_seconds is not None else "its allowance"
            cap = f" of the {timeout_seconds} s allowed" if timeout_seconds else ""
            r.problems.append(
                stopped + f"It was KILLED BY ITS OWN TIMEOUT after {took}{cap}, which is not a "
                "statement about the mesh. A solver start on a large interface costs the same "
                "whatever the timeout is, so raise --timeout past that fixed cost plus the "
                "iterations wanted, and do not raise --iterations.")
        elif exit_code not in (None, 0):
            r.problems.append(
                stopped + f"The solver exited {exit_code}. That is an error and not a verdict on "
                "the mesh until the tail of the log says what it was.")
        else:
            r.problems.append(
                stopped + "It either diverged or hit an error; the tail of the log says which.")
    if r.converged:
        r.notes.append(
            f"every equation met its target by iteration {r.iterations_run} of the "
            f"{spec.iterations} allowed")
    elif r.residuals:
        detail = "; ".join(f"{f} reached {v:.3g} against {t:.0e}" for f, v, t in r.unmet)
        # THE ADVICE DEPENDS ON WHETHER THE CAP WAS REACHED AT ALL. "Raise --iterations" is the
        # right next step for a run that spent all of them and still did not converge. On a run that
        # stopped early it is actively wrong, and it is the expensive kind of wrong: run500 stopped
        # at iteration 10 of 200, so the iteration count was never the binding constraint, and
        # following this sentence would have bought another run with the same ending.
        advice = ("Raise --iterations to tell a slow mesh from a bad one, because at the cap the "
                  "two look identical."
                  if r.iterations_run >= spec.iterations else
                  "This run never reached its iteration cap, so the cap is not what to change: the "
                  "problem above says what stopped it.")
        r.problems.append(
            f"these equations never met their targets: {detail}. On a mesh of reasonable cells "
            "every equation falls; a stalled residual is usually the mesh fighting the solver "
            "rather than the physics being hard. " + advice)
    else:
        r.problems.append(
            "no residuals were printed at all, so the solver never got as far as its first "
            "equation. The tail of the log says why.")
    if r.t_min is not None and r.t_min < spec.inlet_temperature - 1.0:
        # "THE CONVERGED MINIMUM" AND "IN THE ANSWER RATHER THAN ON THE WAY TO IT" ARE CLAIMS ABOUT
        # CONVERGENCE, so they are only made about a run that converged. Said about a field that is
        # still moving they assert the opposite of what this report's own residuals say two
        # paragraphs earlier. It stays a problem either way - a sub-inlet temperature is worth
        # stopping for whatever produced it - so only the words change, not the verdict.
        below = (f"the minimum temperature is {r.t_min:.2f} K, below the "
                 f"{spec.inlet_temperature:.2f} K the coolant enters at. Nothing in this case is a "
                 "heat sink, so there is no physical way to get colder than the inlet: ")
        r.problems.append(
            below + ("this is overshoot, and it is in the answer rather than on the way to it."
                     if r.converged else
                     "this field has not converged, so it cannot be read as overshoot in the "
                     "answer, but it is a non-physical reading and not something to solve past."))
    if (r.t_ever_min is not None and r.t_min is not None
            and r.t_ever_min < spec.inlet_temperature - 1.0 <= r.t_min):
        r.notes.append(
            f"the temperature dipped to {r.t_ever_min:.2f} K during the run and settled at "
            f"{r.t_min:.2f} K. A transient excursion is not a defect - the answer is the converged "
            "field - but one this far below the inlet says the relaxation is aggressive for this "
            "mesh, so a run stopped early on it would be reporting a non-physical field.")
    if not r.mass_closes:
        r.problems.append(
            f"mass does not balance: {r.mass_in} kg/s in against {r.mass_out} out. They should sum "
            "to zero to solver tolerance.")
    comparisons = [("solid side against the heated face", r.heat_gap(r.q_in, r.q_solid)),
                   ("fluid side against the solid side", r.heat_gap(r.q_solid, r.q_fluid)),
                   ("the coolant against the heated face", r.heat_gap(r.q_in, r.q_coolant))]
    if r.q_chip_side is not None or r.q_plate_side is not None:
        # The die-to-plate interface, both sides. Checked only when the mesh has one, so a
        # two-region part is judged by exactly the three comparisons it was judged by before.
        comparisons.append(("the plate side against the die side",
                            r.heat_gap(r.q_chip_side, r.q_plate_side)))
    for label, value in comparisons:
        if value is None:
            # A PROBLEM, not a note. A comparison that could not be made is not a comparison that
            # passed, and the whole claim this harness makes is that four readings of the same watts
            # agree. "could not compare heat" followed by "the heat closes" was the verdict saying
            # something nothing had checked.
            r.problems.append(
                f"the heat could not be compared, {label}: a reading is missing. Either a function "
                "object did not run or a reading came back as zero, and either way nothing here "
                "has checked that the watts going in are the watts coming out.")
        elif value > spec.heat_tol:  # noqa: SIM114
            r.problems.append(
                f"the heat read {label} differs by {value * 100:.1f}%, past the "
                f"{spec.heat_tol * 100:.0f}% allowance. Watts in have to equal watts out at steady "
                "state whatever the mesh looks like, so a gap is either a mesh that is not "
                "transferring what its interface says it is or a run nowhere near converged.")
        else:
            # THE DEPENDENCY IS NAMED ON BOTH ARMS OR ON NEITHER. The arm above says a gap is
            # "either a mesh that is not transferring what its interface says it is or a run
            # nowhere near converged", which is honest. This arm said only that the heat agrees, so
            # on a run where almost nothing has happened two small readings inside the allowance
            # produce a stored note that reads as the mesh conserving energy. On run500 the coolant
            # had picked up 2.789 W of an eventual 2540.3 W, 0.11% of the final figure, and the
            # same five readings that gave a 99.9% gap on one pair could have agreed on another.
            #
            # `heat_tol` was sized for this and says so at its own declaration: 5% is "loose enough
            # not to blame the mesh" for the slop left at the END of a steady run. It is not a
            # tolerance on a run that has not got there.
            r.notes.append(
                f"heat agrees to {value * 100:.2f}%, {label}"
                + ("" if r.converged else
                   ", but this run has not converged, so the watts on both sides are still moving "
                   "and the agreement is not yet evidence about the mesh"))
    return r


__all__ = ["Coolant", "Metal", "SolveSpec", "SolveError", "SolveReport",
           "FLUID", "SOLID", "FLUID_TO_SOLID", "SOLID_TO_FLUID", "MPI_FLAGS", "MPI_SHM_BTL",
           "RESIDUAL_TARGETS", "RESIDUAL_DEFAULT", "residual_target",
           "SOLVER", "inlet_vector", "solid_p", "decompose_dict", "decompose_command",
           "solver_command", "solve_commands", "chunks", "control_dict", "write_case",
           "read_log", "read_dat", "dat_files", "dat_value", "heat_through", "collect",
           "POST", "clear_post", "clear_previous_run", "clear_orphan_processors", "progress"]
