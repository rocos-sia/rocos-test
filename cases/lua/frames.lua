local name = "rocos_test_frame"
local pose = {x=0.01,y=0,z=0,qx=0,qy=0,qz=0,qw=1}
local function contains(list)
  for _,v in ipairs(list) do if v == name then return true end end
  return false
end
assert(robot.IsValidFrameName(name) and not robot.IsValidFrameName(""))
assert(not robot.HasToolFrame(name) and not robot.HasObjectFrame(name))
local tool, object = robot.GetActiveToolFrameName(), robot.GetActiveObjectFrameName()
robot.AddToolFrame(name,pose)
robot.AddObjectFrame(name,pose)
assert(contains(robot.GetToolFrameNames()) and contains(robot.GetObjectFrameNames()))
pose.x = 0.02
robot.SetToolFrame(name,pose)
robot.SetObjectFrame(name,pose)
assert(robot.GetToolFrame(name).x == pose.x and robot.GetObjectFrame(name).x == pose.x)
robot.SetActiveToolFrame(name)
robot.SetActiveObjectFrame(name)
assert(robot.GetActiveToolFrameName() == name and robot.GetActiveObjectFrameName() == name)
assert(robot.GetActiveToolFrame().x == pose.x and robot.GetActiveObjectFrame().x == pose.x)
robot.SaveFrames("test-frames.yaml")
robot.RemoveToolFrame(name)
robot.RemoveObjectFrame(name)
assert(not robot.HasToolFrame(name) and not robot.HasObjectFrame(name))
robot.LoadFrames("test-frames.yaml")
assert(robot.HasToolFrame(name) and robot.HasObjectFrame(name))
robot.SetActiveToolFrame(tool)
robot.SetActiveObjectFrame(object)
robot.RemoveToolFrame(name)
robot.RemoveObjectFrame(name)
assert(not robot.HasToolFrame(name) and not robot.HasObjectFrame(name))
