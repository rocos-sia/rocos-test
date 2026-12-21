-- 边界值、拒绝原因、发生错误后的下一条合法调用
for _,i in ipairs({0,8}) do
  local ok,err = pcall(function() return robot.GetJointPosition(i) end)
  assert(not ok and tostring(err):match("out of range"))
end
robot.Sleep(0)
assert(not pcall(function() robot.Sleep(-1) end))
assert(robot.GetJointCount() == 7)
