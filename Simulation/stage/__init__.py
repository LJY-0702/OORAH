"""Stage demo (V2-09): runs M2-M5 and the scoring live on the laptop, takes the phone's share over a link, serves the projection page.

world.py            the input: ideal measurements, or the spots M1 found in images (V2-05)
phone.py            the link to the phone, and the checks its file must pass
simulated_phone.py  a separate process that speaks the same protocol, with faults on request
processes.py        child processes that can be stopped with everything they started
control.py          the order of work, and the backup
compare.py          phone against laptop, two catalogues against each other
rehearsal.py        an earlier run as the measure of this one
page.py, page.html  the projection page

Nothing here reads truth. score_od.py does, as its own process, after the catalogue is written.
"""
