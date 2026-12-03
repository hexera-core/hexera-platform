# What the acceptance solve has to produce, written down before it finishes

Corintis judge a mesh by whether a conjugate case converges on it. The run is live on the
500-division body-fitted plate (59,415,000 cells, 2000 iteration ceiling, one chunk, a field set
every 25). This file says what the converged answer must be, so the result is checked against a
number I committed to rather than one I read off the output afterwards.

Every input below is read out of the case itself, not assumed.

| input | value | where it comes from |
|---|---|---|
| applied flux | 1,000,000 W/m2 | `0/chip/T`, `domain_box`, `externalWallHeatFluxTemperature` `mode flux` |
| heated area | 2.54034941e-3 m2 | `solve-report.json` `q_in` / the flux |
| heat in | 2540.34941 W | the two above |
| coolant mass flow | 0.0141789984 kg/s | `solve-report.json` `mass_in`, and it closes against `mass_out` |
| Cp | 3600.0 J/kg/K | `constant/fluid/thermophysicalProperties` |
| rho, mu, Pr | 1030.0, 0.0025, 21.4286 | same file |
| inlet temperature | 300 K | `0/fluid/T`, `inlet`, `fixedValue` |

## Why these predictions have no free parameters

The only heat in is the chip's `domain_box`. The only heat out is the outlet. Both the solid's and
the fluid's `domain_box` are `zeroGradient`, so **every watt that enters has to leave with the
coolant** at steady state, and there is nothing to fit:

    mdot * Cp              = 0.0141789984 * 3600.0 = 51.044394 W/K
    converged bulk rise    = 2540.34941 / 51.044394 = 49.76745 K
    converged bulk outlet  = 349.76745 K

## The predictions, with what refutes each

| # | prediction | refuted if | where iteration 9 of the killed run sat |
|---|---|---|---|
| P1 | bulk outlet temperature 349.767 K, a rise of 49.767 K | the converged rise is more than 2% from 49.767 K | not yet readable |
| P2 | `q_coolant` reaches 2540.35 W | it settles more than 5% away | 2.7886 W, **0.110%** of target |
| P3 | `fluid_to_solid` reaches 2540.35 W in magnitude | it settles more than 5% away | 312.93 W, **12.318%** |
| P4 | `solid_to_fluid` reaches -2540.35 W | it settles more than 5% away | -444.52 W, **17.498%** |
| P5 | `solid_to_chip` reaches +2540.35 W | it settles more than 5% away | 443.90 W, **17.474%** |
| P6 | all four readings of the watts agree inside 5% of each other | any pair stalls outside it | 29.6% to 99.9% apart |
| P7 | per-outer-iteration cost stays under the 139.5 s DIC-PCG baseline | the mean over iterations 100 to 200 exceeds it | 104.3 s over iterations 2 to 9 |

**P1 to P6 failing at convergence is a real finding about the mesh or the interface**, and that is
the whole point of running this. P1 to P5 are arithmetic identities of the case, so a converged run
that misses them is not transferring what its interface says it is. P6 is the harness's own
energy-balance gate, which is what the acceptance verdict reports.

`chip_to_solid` is deliberately absent. It is already at 100.003% of target and will stay there: the
chip's only other patch is a fixed-flux condition, so steady conservation **pins** that integral to
-(1e6 x 2.54034941e-3) W whatever the mesh looks like. It is arithmetic, not a measurement, and
reading it as interface health would be reading the applied condition back out of the answer. Judge
that interface by `solid_to_chip` instead, which is the side that has to climb.

## The one prediction I am not confident in

**P8: it needs at least about 260 more outer iterations to converge, and I expect more.** Two
independent extrapolations off the first 9 iterations agree on roughly 260: the fluid's maximum
temperature climbing dead linearly at 0.1911 K per iteration, and the chip-side shortfall decaying
1.73% per iteration. Both are fits over 8 early iterations of a relaxation that must decelerate, so
260 is a floor and not an estimate. The 2000 iteration ceiling is about 55 h at the measured rate
and exists so the answer decides the length rather than an argument picked in advance.

Do not read a decaying increment as a converged temperature: the chip and solid maximum temperature
increments decay at ratio about 0.95 over those iterations, which would put the chip near 314 K, and
conservation forbids it. The coolant outlet alone reaches 349.767 K, so the solid and chip maxima
must end up above that. Any extrapolation that lands below the coolant outlet is refuted before it
is made.

## Not predicted, and worth asking the customer

17% of the coolant's wetted boundary by face count is adiabatic rather than conjugate: the fluid
keeps 928,808 `domain_box` faces at `zeroGradient`, against 4,446,004 coupled to the solid,
including the top face where the fluid and solid bounding boxes coincide. So this case heats the die
and lets the lid lose nothing. That is what the case says and it is what P1 to P5 are derived from,
but if Corintis expect a lid that conducts, the converged numbers change and these predictions are
for a different problem. It is not a mesh question and it is not visible in a short run.
