# The acceptance test, on a body-fitted mesh

Corintis judge a mesh by whether a conjugate case converges on it, not by `checkMesh`. This is that
test, and as of 2026-12-01 it passes on a body-fitted three-region mesh.

## What came out

Reference window, x 19.9533 to 20.7584, z 40.4000 to 41.2050 mm, inside the measured fin field.
5,376 coolant cells, 768 die cells, 6,096 plate cells.

| | |
|---|---|
| Solver | `chtMultiRegionSimpleFoam`, 4 ranks |
| Converged | **yes, at iteration 500** of the 1500 allowed |
| Coolant | water + 25% propylene glycol, rho 1030, Cp 3600, mu 2.5e-3, k 0.42 (Pr 21.4) |
| Plate | copper, k 401 W/m/K |
| Die | silicon, k 148 W/m/K |
| Driving | 1.0 m/s in at `inlet` on zmin, 100 W/cm2 into `chip/domain_box`, coolant in at 300 K |
| T | 299.99995 to 333.24047 K |
| Mass | -6.21816512e-04 kg/s in, +6.21816512e-04 out, **closes** |

Six readings of the same watts, across two interfaces:

| Reading | Watts | Agreement |
|---|---|---|
| In, through the die's face | 2.028 | reference |
| Die side of the die interface | -2.028 | 0.00% |
| Plate side of the die interface | 2.028 | 0.00% |
| Plate side of the coolant interface | -2.028 | 0.00% |
| Coolant side of the coolant interface | 2.028 | 0.00% |
| Carried away by the coolant | 2.026 | 0.11% |

`solve exit 0`. The verdict reads: the mesh held up, it solves, it conserves mass, and the heat
closes both ways.

## What this does and does not say

It says the mesh is solvable and conserves energy on a part with two conformal interfaces, which is
the thing that has killed deliveries before: a coolant region in 15 disconnected islands passed
every geometric check `checkMesh` has and died in the preconditioner, and a sealed coolant region
did the same.

It does not say the answer is right. Measured on the two-region unit cells, 2026-10-22: a mesh 27.5%
short of its CAD on coolant volume closed all four heat readings to 0.00% and reported a coolant
rise of 32.66 K against the 5-across mesh's 20.18 K. Energy conservation is a property of the
discretisation, so watts in equal watts out on any closed mesh, correct or not. Bounding the
discretisation error needs three meshes and `devtools/semiconductor/convergence.py`.

And every temperature here is ours, not Corintis'. The window is cut out of the middle of the fin
field, so both ends are our cut planes rather than their ports; the flow rate is what I set; and
the heat is spread over the die's footprint rather than the power map their file does not carry.

## How it is run

    python3 devtools/semiconductor/bodyfit_solve.py <run-dir>

It reads the regions and patches off the mesh, measures which way the coolant goes, cuts an inlet
and an outlet out of the outer patch, writes the case, decomposes, solves in chunks, and audits.
Every number it uses is printed before it runs.

## The seven things that had to be fixed first

Each of these is silent, and five of the seven were found by driving the chain on a real mesh rather
than by reading the code.

1. **The die's interface became an adiabatic wall.** `solid_T` tested for exactly `solid_to_fluid`,
   which is right for two regions. `solid_to_chip` fell to the `else` branch and came out
   `zeroGradient`, so the run cooled a part whose die was insulated from the plate it sits in. Any
   patch named `region_to_something` is now an interface.

2. **Nothing measured the watts going in.** `wallHeatFlux` takes one region, so with the heat
   entering through the die the heated patch was not on the solid's object at all. q_in came back
   as nothing, every comparison against it was skipped, and the verdict read well on no evidence.

3. **The plate was silicon.** 148 W/m/K instead of 401, which in a conjugate problem is most of the
   resistance between the die and the coolant.

4. **A cut plane read as six metres.** The blockMeshDict parse matched every parenthesised triple,
   and `hex (0 1 3 2 8 9 11 10) (466 4 497) simpleGrading (1 1 1)` offers three. The outlet slab
   was cut at x = 6 m and caught no faces, which reads exactly like a window in the wrong place.

5. **`topoSet exited 127`.** OpenFOAM is in the mesh image, not on the host. 127 is the shell
   saying it could not find the program, and it was being reported as the ports not being makeable.

6. **The inlet was cut across the fins.** The fine refinement is in x because that resolves the
   channel width, so the fins run along z. A cut at one x lands wholly inside a channel or wholly
   inside a fin: 112 faces at xmin and nothing at xmax. The flow axis is now measured as the axis
   whose both opposite faces carry open area, and the largest single open face is xmin, which is the
   wrong answer.

7. **The run resumed the previous run.** `controlDict` uses `startFrom latestTime`, because the run
   is chunked, because none of this solver's own stopping mechanisms work. A corrected case was
   written, decomposed and ignored: the inlet in the latest time still read `(1 0 0)` from before
   the axis was fixed, so the coolant was driven into the fin sidewalls, the mass flux was exactly
   zero and the metal heated to 562 K. It looked entirely like a mesh problem.

Worth keeping from the last one: **the four-way heat audit could not have caught it.** Watts in
equal watts out on a sealed conducting block just as well as on a flowing one. What caught it was
the mass balance reading 0.0 kg/s in, which has no other explanation.

## Still open

- **The plate.** This is a 12,240 cell window. `bodyfit-plate2-12011917` is meshing the full fin
  field, 59,058,510 cells, and the acceptance test has never been run at that size.
- **A grid convergence study.** Three meshes of the same part, `convergence.py`, to bound the
  discretisation error rather than only the energy balance.
- **The die's heated face is its whole outer boundary**, which includes the x and z cut faces of the
  window, not just the floor. q_in is exact either way because the flux is fixed, but the heated
  area is larger than the die's footprint and that is worth stating when a temperature is quoted.
