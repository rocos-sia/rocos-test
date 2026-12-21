assert(robot.IsEnabled() and robot.GetState()=="STOPPED")
local p,via,goal = robot.GetFlange(),robot.GetFlange(),robot.GetFlange()
via.x, via.y = p.x+0.003*(1-math.sqrt(0.5)),p.y-0.003*math.sqrt(0.5)
goal.x,goal.y = p.x+0.003,p.y-0.003
robot.MoveCByPoints(p,via,goal,0.012,0.08,0.5)
assert(not robot.IsMotionBusy() and math.abs(robot.GetFlange().y-goal.y)<0.001)
