# Projects

## Deleting a project

Only a draft can be deleted; the delete is soft (number and external reference stay on the row).
A project holding budget cannot be deleted (D-44): if any of allocated, reserved, committed or
actual is not zero, the delete is refused with `409 balance_not_zero`. Release or transfer the
budget first, then delete again.
