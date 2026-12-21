-- Disabled, malformed targets. The binding must reject before dispatch.
assert(robot.IsDisabled())
local function reject(f, pattern)
  local ok,err = pcall(f)
  assert(not ok and tostring(err):match(pattern), tostring(err))
end
reject(function() robot.MoveJ({}) end,"joint count")
reject(function() robot.MoveL({}) end,"pose.x")
reject(function() robot.MoveJ_IK({}) end,"pose.x")
reject(function() robot.MoveL_FK({}) end,"joint count")
reject(function() robot.MoveCByCenter({},{},1) end,"pose.x")
reject(function() robot.MoveCByPoints({},{},{}) end,"pose.x")
assert(robot.IsDisabled() and not robot.IsMotionBusy())
