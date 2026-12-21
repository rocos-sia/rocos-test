-- HTTP has started a single slow, bounded MoveJ in this same lease.
assert(robot.GetState()=="RUNNING")
robot.PauseMotion()
for i=1,300 do
  if robot.GetState()=="PAUSED" then break end
  robot.Sleep(5)
end
assert(robot.GetState()=="PAUSED" and robot.IsMotionBusy())
local q=robot.GetJointPosition(1)
robot.Sleep(100)
assert(math.abs(q-robot.GetJointPosition(1)) < 0.0005)
robot.ResumeMotion()
