- `code_fix`: the code is wrong, or no longer fits what it gets.
- `config_fix`: a setting has to change, and no code.
- `data_backfill`: data that is already wrong or missing has to be repaired. New code alone does not do that.
  A day that is only missing because a task stopped, and comes when that task runs again, is not this.
  To replay the rows of a dead-letter queue is a `data_backfill`.
- `retry_wait`: nothing is broken on our side, and running it again later is enough.
- `human_action`: only a person can do it, for example with access that you do not have.
