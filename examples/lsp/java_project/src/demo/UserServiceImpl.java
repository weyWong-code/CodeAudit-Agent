package demo;

public class UserServiceImpl implements UserService {
    @Override
    public String greet(String name) {
        return "你好 " + name;
    }
}
