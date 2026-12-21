assert(robot.IsEnabled() and robot.GetState()=="STOPPED")
local p = robot.GetFlange()
local center = {x=p.x+0.003,y=p.y,z=p.z,qx=0,qy=0,qz=0,qw=1}
robot.MoveCByCenter(p,center,math.pi/2,0.012,0.08,0.5)
assert(not robot.IsMotionBusy() and math.abs(robot.GetFlange().y-p.y+0.003)<0.001)
