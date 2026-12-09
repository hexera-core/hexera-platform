# Where the solver work stands, 9 December

I keep being asked what is left on the solver side, so this is the whole list in one place. Every
row says what I measured, not what I expect.

## What is settled

| # | Finding | How I know |
|---|---------|-----------|
| 1 | A conjugate case built the way we build them conserves energy. The 12,000 cell control case (two solids plus a fluid, mappedWall coupling, chtMultiRegionSimpleFoam, serial) closes its energy balance to -0.001033%. | /mnt/work/wincht, run to convergence |
| 2 | Implicit coupling is not available to us. OpenFOAM's coupledEnergyField destroyed that same converged case in 6 iterations, serial, across three dictionary variants. | three runs, same outcome each time |
| 3 | The segregated solver at scale converges to a steady WRONG answer. Residuals fall, the run is steady, and the fluid temperature rise settles 22.8% above the closed form value for the imposed wall power. The solid die conserves exactly, so the error is on the fluid side. | 13M cell plate run |
| 4 | Under relaxing an equation is an energy source. fvMatrix::relax adds D*(1/alpha-1)*delta_h per cell to the right hand side: 533 W at 13M cells, nothing measurable at 12k. 533 W is the same order as the chip power, so it is not a rounding effect. | derived from the source, then measured per cell |
| 5 | Residual is not closure. On one run the residual fell for 393 iterations while the energy imbalance rose to 51%. Any acceptance test built on residuals alone is worthless here. | run log |
| 6 | A conjugate start costs about 1.8 h before iteration 1 prints. That is the mappedWall interpolation map, built once per SIDE, reading zero bytes while it does. | read_bytes was zero throughout |
| 7 | The cost of the plate solve is the 4.43M face interface, not MPI and not GAMG. | decomposition study |
| 8 | An absolute pressure tolerance GAMG cannot reach burns the full maxIter in V cycles with no gain. | 1000 V cycles, no improvement |
| 9 | The solid level mode is controllable: it recovers from plus or minus 20 K with a time constant of about 37 iterations. One earlier run walked away instead, which is a per region a and b problem rather than a solver defect. | control case sweep |
| 10 | Two case construction defects are fixed. chtMultiRegionSimpleFoam reads system/fvSchemes and system/fvSolution at the CASE ROOT, not only per region, and solidThermo reads p as well as T so both solid regions need 0/<region>/p. Both aborted a launch 11 s in. | the generator now writes all four files, and the chain reports 2 of 2 root dicts and 2 of 2 solid p |
| 11 | Docker needs --shm-size=16g or MPI floods the log with tens of millions of retry lines, about 300 MB of log per iteration. | 62M retry lines on one run |

## What is open

| # | Open item | What it needs | Blocked on |
|---|-----------|---------------|-----------|
| A | Does the full plate conjugate case run end to end at all | the chain running now on cht-plate-1207c: fetch, build, decompose 40 ranks, solve to endTime 40, upload, self delete | nothing, it is running |
| B | The cause of the 22.8% error is a hypothesis, not a measurement | the leading candidate is the relaxation source of row 4. The experiment that would refute it is a run with the energy equation unrelaxed and everything else identical | a solver start, so about 2 h per attempt |
| C | A convergence case the customer would accept | Corintis judge a mesh by whether a CHT case converges on it, not by checkMesh. So we need one case on OUR mesh whose energy balance closes, and an honest statement of what it covers | B first, then one run |
| D | The acceptance test itself | an exact definition a script can evaluate from log.run: which fluxes, which function objects, what tolerance, over how many iterations, such that a falling residual cannot pass it | writing, not running |
| E | Whether a reduction is legitimate | a subset of the real plate mesh (a few channels plus their metal, real body fitted cells, real conformal interface) would solve in minutes instead of hours. The question is what claim that supports | decide with D |

## What I am not doing

I am not trying to deliver a solved plate. We sell the mesh. The point of a converging case is to
show that the mesh supports one, which is the customer's own acceptance criterion. A run that
converges is evidence about the mesh. It is not a product.
