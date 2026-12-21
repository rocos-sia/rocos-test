-- Only run after the harness checks and previews both absolute targets.
assert(robot.IsEnabled() and robot.GetState() == "STOPPED")
local origin = {0,0,0,0,0,0,0}
for i=1,7 do assert(math.abs(robot.GetJointPosition(i)) < 0.001) end
robot.MoveJ({0.01,0,0,0,0,0,0},0.1,0.5,2)
assert(robot.GetJointPosition(1) > 0)
robot.MoveJ(origin,0.1,0.5,2)
assert(not robot.IsMotionBusy())
