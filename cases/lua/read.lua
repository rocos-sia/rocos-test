-- Talon 七轴，只读查询和 Lua 语言断言
local function finite(x)
  assert(type(x) == "number" and math.abs(x) < math.huge)
end
local n = robot.GetJointCount()
assert(n == 7)
local enabled = robot.IsEnabled()
assert(robot.IsDisabled() == (not enabled))
assert(robot.GetState() == (enabled and "STOPPED" or "IDLE"))
assert(not robot.IsRunning() and not robot.IsMotionBusy())
assert(robot.IsControlActive() == enabled)
for i = 1,n do
  assert(robot.GetJointName(i) == "joint_"..i)
  finite(robot.GetJointPosition(i))
  finite(robot.GetJointVelocity(i))
  finite(robot.GetJointTorque(i))
  finite(robot.GetJointLoadTorque(i))
  finite(robot.GetJointTorqueFilter(i))
  local sensor = robot.GetJointSensorTorque(i)
  if sensor ~= nil then finite(sensor) end
  assert(type(robot.GetJointStatus(i)) == "number")
end
local flange, tcp = robot.GetFlange(), robot.GetTcpPose()
for _,k in ipairs({"x","y","z","qx","qy","qz","qw"}) do
  finite(flange[k])
  finite(tcp[k])
  if robot.GetActiveToolFrameName() == "" then
    assert(math.abs(flange[k] - tcp[k]) < 1e-6)
  end
end
assert(robot.GetImpedanceParams():match("^%s*{"))
local count = 0
while count < 2 do
  robot.Sleep(5)
  count = count + 1
end
assert(count == 2)
