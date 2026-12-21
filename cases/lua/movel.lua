assert(robot.IsEnabled() and robot.GetState()=="STOPPED")
local p = robot.GetFlange()
p.y = p.y + 0.003
robot.MoveL(p,"",0.012,0.08,0.5)
assert(not robot.IsMotionBusy() and math.abs(robot.GetFlange().y-p.y)<0.001)
