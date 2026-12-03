-- Clears test clicks on the agent page so they do not mix into the acceptance run.
-- DESTRUCTIVE: deletes every recorded confirmation and every recorded "opened" time. The waiting list then shows all
-- bookings again. Stored suggestions are kept. Run it only when you mean to start the timed run from nothing.
delete from public.rebooking_confirmations;
delete from public.booking_opens;
