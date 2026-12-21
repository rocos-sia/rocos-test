-- No task or active fault. Expect explicit rejection, never trigger a motion.
assert(robot.GetState() == "IDLE")
local function reject(f, name)
  local ok,err = pcall(f)
  assert(not ok and tostring(err):find(name.." failed",1,true))
  assert(robot.IsDisabled() and not robot.IsMotionBusy())
end
reject(function() robot.PauseMotion() end,"PauseMotion")
reject(function() robot.ResumeMotion() end,"ResumeMotion")
reject(function() robot.StopMotion() end,"StopMotion")
reject(function() robot.ResetFault() end,"ResetFault")
