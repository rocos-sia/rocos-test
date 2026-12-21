-- Relative file names resolve inside the private App process working directory.
assert(robot.GetState() == "IDLE")
local had = robot.HasLoadParameters()
local mass, com = robot.GetLoadMass(), robot.GetLoadCom()
robot.SetLoadParameters(0.25,{x=0,y=0,z=0.01})
assert(robot.HasLoadParameters() and robot.GetLoadMass() == 0.25)
robot.SaveLoadParameters("test-load.yaml")
robot.SetLoadParameters(0.5,{x=0,y=0,z=0})
robot.LoadLoadParameters("test-load.yaml")
assert(robot.GetLoadMass() == 0.25 and robot.GetLoadCom().z == 0.01)
if had then robot.SetLoadParameters(mass,com) end
