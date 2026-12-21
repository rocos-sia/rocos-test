assert(robot.IsEnabled() and robot.GetState()=="STOPPED")
local p = robot.GetFlange()
p.y = p.y + 0.003
robot.MoveJ_IK(p,0.1,0.5,2)
assert(not robot.IsMotionBusy() and math.abs(robot.GetFlange().y-p.y)<0.001)
