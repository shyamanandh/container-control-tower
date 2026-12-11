# EDI basics

The terminal learns what happens to containers from EDI messages (EDIFACT files). The data in
this project is synthetic.

## The three message types

COPRAR is the load list: the containers a vessel is expected to load. CODECO reports gate
movements: a container entering the terminal (gate-in) or leaving it (gate-out). COARRI reports
what the vessel work did: containers discharged from a vessel, or confirmation of what was loaded.

## What the events mean

A discharge starts the import clock. A gate-out ends it. A gate-in starts the export clock and a
loading confirmation ends it. A container on a load list with no gate-in after the export cut-off
is a problem to chase. A container reported as not loaded after the vessel departed is also a
problem.

## Why information can be late or missing

Files arrive at different times, so a status is only as fresh as the newest file received. This
system answers questions as of the latest data snapshot, not as of the clock on the wall. A
container may show as unknown if no message about it has arrived yet. Messages with errors, such
as a wrong check digit in the container number, are flagged by the validation rules and may need
a person to look at them.
