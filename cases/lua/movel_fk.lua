assert(robot.IsEnabled() and robot.GetState()=="STOPPED")
local q = {0,0.18,0,-0.36,0,0.18,0.025}
-- Rotate the last joint at fixed translation.
robot.MoveL_FK(q,"",0.012,0.08,0.5)
assert(not robot.IsMotionBusy())
