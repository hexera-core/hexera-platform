# How good is the feature recogniser? (13 Dec)

`cad/simplify/recognise.py` names holes, fillets ("blends") and chamfers by the type of each face's surface and how the
faces meet. Everything simplification removes comes from it, so its mistakes decide what is ever tried. This measures
them, and says what each kind of mistake is now answered by.

## The measurement

Each candidate of 9 parts was rendered twice (devtools: the part see-through, the candidate's faces in orange, one view
along the feature's thinnest extent and one oblique) and labelled by hand from the pictures: 66 candidates, the 8 the
part's ranking puts first on each part (the pneumatic cylinder, 2). Labels: `cosmetic` (a candidate as recognised),
`inside` (an inside fillet - right, and the rules already keep it), `fastener` (a hole a screw, pin, rod or insert
goes through), `functional_bore` (a main bore or passage), `misread` (not the feature it is called).

| | corpus parts (NIST, ABC, heat sink: 24) | real assemblies (unsimplified_cad: 42) |
|---|---|---|
| right and sensible to try (`cosmetic`, `inside`) | 24 | 17 |
| a hole a fastener goes through | 0 | 16 |
| misread (and one main bore) | 0 | 9 |

- **On machined single parts it is right**: every candidate of the NIST part, the heat sink and the ABC plate is the
  feature it is called.
- **On real assemblies it does not know what a feature is for.** The 9: the servo ball valve's main bore offered as a
  hole (r 6.8, the valve's flow passage), two of its gear's tooth roots read as holes, five bends of a pin header's
  bent legs read as fillets, and a hinge's pin barrel read as a slot end.
- **It never proposes** screws, rods, threads, slots or small parts - which is where an assembly's cells are.

### What the labels missed

The 16 "fastener" holes were labelled by what they are for. Measured by what is IN them (below), they split:
on the pneumatic cylinder the screws and the piston are modelled and their holes are occupied; on the toolhead and the
quadruped frame the screws are not modelled at all (the corpus list counts none), so those holes are empty - and an
empty screw hole is a fair candidate: whether filling it matters is the stiffness check's to say, and a customer who
loads it marks it.

## What answers each mistake

- **A hole another solid passes through** - exact, no model: `cad/simplify/occupancy.occupied` samples points on the
  hole's own axis and asks the kernel whether another solid holds them. On the pneumatic cylinder it finds 11, every
  one right (the end caps' screw holes, held by the two modelled cap screws; the bores, by the piston); 0.02 s to 3 s
  an assembly. Such a hole is kept (`occupied`) before any removal is spent on it; a part off the axis (a dowel beside
  a hole) is still caught after the removal by the overlap guard.
- **Coaxial holes through two solids** - exact: `occupancy.joints`, a bolt's path through a joint whether or not the
  bolt is modelled (9 holes on the toolhead, 63 on the quadruped frame). Recorded for the reviewer, never a rule on its
  own.
- **A feature that is not what it is called, or a passage that is no feature** - not geometry: the reviewer
  (`agents/simplify_review`), an external vision model shown the same pictures, in the same off / shadow / live posture
  as the planner. It may keep a feature in the part or move it later; it never makes a removal safe - the simulation
  check still decides every one.

The labels are the reference the reviewer is scored against before it may act.

## The reviewer in shadow, live (13 Dec)

Six of the labelled parts through dev-raymond with simplification ticked, the reviewer in shadow (50b2d67): 137
candidates reviewed, none unreviewed, no reply declined; $0.96 in all, about $0.16 a part (three sheets of eight).

| label | reviewer agrees | it does not |
|---|---|---|
| must stay (`misread`, `functional_bore`) | 8 of 8 kept | - |
| `cosmetic` | 13 of 24 tried | 11 kept |

- Every feature that must stay was kept: the valve's flow bore ("passage", 0.96), its gear's tooth roots ("unsure",
  0.62, kept), the header's five pin bends ("misread", 0.99).
- Past the labels it named what the rules cannot: a cross-recessed screw head's drive recess read as three fillets,
  the formed bends of a hinge's sheet-metal tabs read as fillets, the servo's splined shaft bore read as a hole.
- Of the 11 cosmetic candidates it kept: 3 are its mistakes (the header's housing edge rounds, read as pin shafts);
  8 are a policy, not a mistake - it keeps a hole's mouth rounds and counterbored mounting holes as fastener seats,
  because the prompt keeps anything not cosmetic. A fastener hole is where a real analysis puts its supports and
  loads, where the standard test load's 0.1% says nothing; so this is the owner's call, not the reviewer's.
- It read the run's request text as the customer's words and kept two rounds for "every face kept as a named group" -
  the application's own declaration. Fixed: it is shown the user's notes only (`user_notes.words_block`, 10b19db).
- Every error is a keep: a wrong review costs a removal, never accuracy.
